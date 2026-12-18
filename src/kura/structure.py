"""Structure du vault : renommages (E82), modèles et projets (E84), état des commits (E87).

Suite de :mod:`kura.operations` (mêmes règles : toute décision par :mod:`kura.policy`, tout accès
fichier par :mod:`kura.vault`). :class:`StructureOps` est la classe servie par :mod:`kura.api`.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any

from kura import frontmatter as fmod
from kura import markdown as md
from kura import paths, policy
from kura.auth import Principal
from kura.categories import folder_of
from kura.frontmatter import jsonable
from kura.links import Resolver, strip_md, target_key
from kura.operations import MAX_NOTE_BYTES, Operations, OpError, OpResult, _str_arg, not_found, safe_filename
from kura.services import Services
from kura.util import dumps, fm_now, new_id
from kura.vault import FileTooLarge, NoteFile, Vault

# Notes d'un projet : (suffixe du nom, modèle, type par défaut). La première est la page principale.
PROJECT_NOTES: tuple[tuple[str, str, str], ...] = (
    ("", "Modèle - Projet - Page principale", "project"),
    (" - Décisions", "Modèle - Projet - Décisions", "decision"),
    (" - Journal", "Modèle - Projet - Journal", "journal"),
)
PROJECT_NAME_MAX = 80
MAX_PROJECTS = 500
_VAR = re.compile(r"\{\{\s*([^{}\n]+?)\s*\}\}")
_TEMPLATE_HINT = (
    "le modèle doit exister, être lisible par ce jeton (catégorie), et ses {{…}} de front matter être entre guillemets"
)


def _fold(raw: str) -> str:
    """Sans accents ni casse."""
    s = unicodedata.normalize("NFKD", raw)
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def _var_key(raw: str) -> str:
    """« Memento ID » → ``memento_id`` ; sans accents ni casse."""
    return re.sub(r"[\s-]+", "_", _fold(raw).strip())


def _area_key(raw: str) -> str:
    """« [[2. Areas/Santé|x]] », « Santé.md » ou « santé » → ``santé``."""
    links = md.frontmatter_links(raw)
    return unicodedata.normalize("NFC", target_key(links[0][0] if links else raw))


def _flat(value: object) -> list[str]:
    if isinstance(value, list | tuple):
        return [x for v in value for x in _flat(v)]
    return [] if value is None or value == "" else [str(value)]


def _read_only() -> OpError:
    return OpError("forbidden", "Source en lecture seule.")


class StructureOps(Operations):
    def __init__(self, svc: Services) -> None:
        super().__init__(svc)
        self._rename_lock = threading.Lock()  # un renommage à la fois (il touche plusieurs notes)

    def _need(self, p: Principal, nf: NoteFile, *rights: str) -> None:
        for right in rights:
            d = policy.write_access(p.scope, nf.facts(), right)
            if d.code is policy.Code.NOT_FOUND:
                raise not_found()
            if not d.allowed:
                raise OpError("forbidden", d.reason[:1].upper() + d.reason[1:] + ".")

    def _config_paths(self) -> list[str]:
        rt = self.svc.runtime
        dirs = [rt.inbox_dir(), rt.projects_root(), rt.templates_dir()]
        return [*self.svc.vault.guide_candidates(), *dirs]

    # -- liens (E82) --------------------------------------------------------------------------
    def _link_sources(self, moved: dict[str, str]) -> list[str]:
        """Notes dont un lien peut viser une des notes renommées."""
        keys = {target_key(paths.split_source(old)[1]) for old in moved}
        return sorted({r[0] for r in self.svc.db.fetchall("SELECT src, target_key FROM links") if r[1] in keys})

    def _relinked(self, nf: NoteFile, src: str, resolver: Resolver, moved: dict[str, str]) -> tuple[str, bool]:
        """(texte de ``nf`` avec ses liens à jour, reste-t-il un lien ambigu). ``src`` = son ancien chemin."""
        left = False

        def retarget(target: str, kind: str) -> str | None:
            nonlocal left
            new, ambiguous = resolver.retarget(src, target, kind, moved)
            left = left or ambiguous
            return new

        assert nf.text is not None
        text = nf.parsed.fm_block + md.rewrite_links(nf.parsed.body, retarget)
        extra = self._extra_protected()
        fields: dict[str, Any] = {}
        for k, v in (nf.parsed.frontmatter or {}).items():
            if policy.is_protected(k, extra):
                continue
            if isinstance(v, str):
                new: Any = md.rewrite_links(v, retarget)
            elif isinstance(v, list):
                new = [md.rewrite_links(x, retarget) if isinstance(x, str) else x for x in v]
            else:
                continue
            if new != v:
                fields[k] = new
        return (fmod.update_text(text, fields) if fields else text), left

    def _rewrite_sources(
        self, p: Principal, sources: list[str], resolver: Resolver, moved: dict[str, str]
    ) -> tuple[list[tuple[str, Path]], list[str]]:
        """Réécrit les liens des notes où le jeton a l'Écriture. ``updated`` n'est pas touché : le contenu n'a
        pas changé. Renvoie (notes réécrites, notes VISIBLES dont un lien reste à réparer)."""
        done: list[tuple[str, Path]] = []
        todo: list[str] = []
        for src in sources:
            cur = moved.get(src, src)
            try:
                rel, disk = self.svc.vault.resolve(cur)
                with self.svc.vault.lock(rel):
                    nf = self.svc.vault.read_disk(rel, disk)
                    if nf.text is None or not policy.visibility(p.scope, nf.facts()).allowed:
                        continue
                    text, left = self._relinked(nf, src, resolver, moved)
                    changed = text != nf.parsed.fm_block + nf.parsed.body
                    if changed:
                        allowed = policy.write_access(p.scope, nf.facts()).allowed
                        data = text.encode("utf-8")
                        if allowed and self.svc.vault.is_writable(rel) and len(data) <= MAX_NOTE_BYTES:
                            self._assert_protected_unchanged(nf, text, frozenset())
                            self.svc.vault.atomic_write(disk, data)
                            self.svc.indexer.index_note(self.svc.vault.read_disk(rel, disk))
                            done.append((rel, disk))
                        else:
                            left = True
                    if left:
                        todo.append(rel)
            except (paths.PathError, FileTooLarge):
                continue
            except (OpError, ValueError, OSError):
                todo.append(cur)
        return done, todo

    @staticmethod
    def _link_guidance(todo: list[str]) -> list[str]:
        out = []
        if todo:
            out.append(
                f"{len(todo)} note(s) visible(s) gardent un lien vers l'ancien nom (pas de droit d'écriture, ou nom "
                "porté par plusieurs notes) : à réparer (C5)."
            )
        out.append(
            "Les notes que ce jeton ne voit pas ne sont ni modifiées ni signalées : broken_links (classifier, C5)."
        )
        return out

    # -- renommages (E82) -----------------------------------------------------------------------
    def rename_note(self, p: Principal, path: object, new_title: object, request_id: str) -> OpResult:
        """Change le titre (front matter), le nom du fichier et les liens. Droits Déplacement et Métadonnées."""
        title = _str_arg("new_title", new_title, max_len=200, single_line=True).strip()
        if not title:
            raise OpError("invalid_argument", "new_title est requis.")
        rel, disk = self._resolve(path)
        target = self.svc.vault.of(rel)
        folder = folder_of(target.local(rel))
        try:
            local = paths.check_note_path(f"{folder}/{safe_filename(title)}.md".lstrip("/"), p.scope.exclude)
        except paths.PathError:
            raise OpError("invalid_argument", "Titre inutilisable comme nom de fichier.") from None
        new_rel = target.canon(local)
        with self._rename_lock:
            with self.svc.vault.lock(rel):
                nf = self._read(rel, disk)
                self._need(p, nf, "move", "meta")
                if not target.writable:
                    raise _read_only()
                if new_rel != rel and rel in self.svc.vault.guide_candidates():
                    raise OpError("forbidden", "Le guide des agents ne se renomme pas (chemin de la configuration).")
                if not policy.path_in_scope(p.scope, new_rel).allowed:
                    raise OpError("forbidden", "Ce nom est hors des chemins autorisés de ce jeton.")
                resolver, moved = self._resolver(), {rel: new_rel}
                sources = self._link_sources(moved) if new_rel != rel else []
                try:
                    stamp = {"title": title, "updated": fm_now(), policy.F_LAST_EDITOR: p.name}
                    data = fmod.update_text(nf.text or "", stamp)
                except ValueError:
                    raise OpError("invalid_argument", "Front matter non modifiable.") from None
                self._assert_protected_unchanged(nf, data, policy.KURA_STAMPED)
                new_disk = disk
                if new_rel != rel:
                    new_disk = self._rename_disk(target, disk, disk.parent / local.rsplit("/", 1)[-1])
                self.svc.vault.atomic_write(new_disk, data.encode("utf-8"))
                if new_rel != rel:
                    self.svc.indexer.remove(rel)
                self.svc.indexer.index_note(self.svc.vault.read_disk(new_rel, new_disk))
            done, todo = self._rewrite_sources(p, sources, resolver, moved)
            written = self._read(new_rel, new_disk)
            sha, warning = self.svc.git_for(new_rel).commit_agent_write(
                new_disk,
                token_name=p.name,
                token_id=p.token_id,
                tool="rename_note",
                request_id=request_id,
                removed=(disk,) if new_rel != rel else (),
                others=tuple(d for r, d in done if r != new_rel),
            )
        if new_rel != rel:
            self._log_change(
                "renamed", new_rel, p, old_path=rel, category=policy.note_key(p.scope, nf.facts().category)
            )
        out: dict[str, Any] = {
            "path": new_rel,
            "old_path": rel,
            "title": title,
            "etag": written.etag,
            "commit": sha,
            "obsidian_uri": self._obsidian_uri(new_rel),
            "links_updated": [r for r, _d in done],
            "links_to_repair": todo,
            "guidance": self._link_guidance(todo),
        }
        if warning:
            out["warning"] = warning
        return OpResult(out, touched=list(dict.fromkeys([rel, new_rel, *(r for r, _d in done)])), commit=sha)

    @staticmethod
    def _rename_disk(target: Vault, src: Path, dst: Path) -> Path:
        """Renomme un fichier dans son dossier sans rien écraser ; changement de casse seul accepté (macOS)."""
        with contextlib.suppress(OSError):
            if os.path.samefile(src, dst):
                os.rename(src, dst)
                return dst
        try:
            return target.move_exclusive(src, src.parent, dst.name)
        except FileExistsError:
            raise OpError("conflict", "Une note porte déjà ce nom dans ce dossier.") from None

    def rename_folder(self, p: Principal, path: object, new_name: object, request_id: str) -> OpResult:
        """Renomme un dossier et met à jour les liens qui citent son chemin. Capacité Arborescence, et droit
        Déplacement sur TOUTES ses notes ; jamais au premier niveau. Les notes gardent leur nom."""
        name = _str_arg("new_name", new_name, max_len=100, single_line=True).strip()
        if name != safe_filename(name):
            raise OpError("invalid_argument", "new_name : nom de dossier invalide.")
        source, old = self._parse_folder(path)
        target = self.svc.vault.get(source)
        if target is None or old not in self._visible_folders(p):
            raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).")
        old_local = target.local(old)
        if "tree" not in p.scope.caps or "/" not in old_local:
            raise OpError(
                "forbidden", "Il faut la capacité Arborescence, et un dossier qui n'est pas au premier niveau."
            )
        if not target.writable:
            raise _read_only()
        new_local = f"{old_local.rsplit('/', 1)[0]}/{name}"
        new = target.canon(new_local)
        if new == old:
            raise OpError("invalid_argument", "Le dossier porte déjà ce nom.")
        if paths.dir_excluded(new_local, target.excludes()) or not policy.folder_in_scope(p.scope, new).allowed:
            raise OpError("invalid_path", "Ce nom est exclu ou hors des chemins autorisés.")
        if any(c == old or c.startswith(old + "/") for c in self._config_paths()):
            raise OpError("forbidden", "Dossier cité par la configuration de Kura : à renommer par l'administrateur.")
        with self._rename_lock, contextlib.ExitStack() as stack:
            disk = paths.safe_resolve(target.root, old_local, expect="dir")
            dst = disk.parent / name
            if os.path.lexists(dst) and not os.path.samefile(disk, dst):
                raise OpError("conflict", "Un dossier ou un fichier porte déjà ce nom.")
            notes = self._folder_notes(p, target, disk, old_local, new_local)
            for rel in notes:
                stack.enter_context(self.svc.vault.lock(rel))
            moved = {rel: new + rel[len(old) :] for rel in notes}
            resolver, sources = self._resolver(), self._link_sources(moved)
            os.rename(disk, dst)
            for rel, new_rel in moved.items():
                self.svc.indexer.remove(rel)
                self.svc.indexer.index_path(new_rel)
            dirs = self.svc.indexer.dirs
            self.svc.indexer.dirs = frozenset(
                new + d[len(old) :] if d == old or d.startswith(old + "/") else d for d in dirs
            )
            self.svc.folders.rename(old, new)
            done, todo = self._rewrite_sources(p, sources, resolver, moved)
            outside = [(r, d) for r, d in done if not r.startswith(new + "/")]
            sha, warning = self.svc.git_for(new).commit_agent_write(
                dst,
                token_name=p.name,
                token_id=p.token_id,
                tool="rename_folder",
                request_id=request_id,
                removed=(disk,),
                others=tuple(d for _r, d in outside),
            )
        self._log_change("folder_renamed", new, p, old_path=old)
        old_name = old_local.rsplit("/", 1)[-1].lower()
        same = [n for n in moved.values() if strip_md(n.rsplit("/", 1)[-1]).lower().startswith(old_name)]
        guidance = self._link_guidance(todo)
        if same:
            guidance.insert(0, f"{len(same)} note(s) portent encore l'ancien nom : les renommer avec rename_note.")
        out: dict[str, Any] = {
            "path": new,
            "old_path": old,
            "notes_moved": len(moved),
            "notes_with_old_name": same,
            "commit": sha,
            "links_updated": [r for r, _d in done],
            "links_to_repair": todo,
            "guidance": guidance,
        }
        if warning:
            out["warning"] = warning
        return OpResult(out, touched=[*moved.values(), *(r for r, _d in outside)][:200], commit=sha)

    def _folder_notes(self, p: Principal, target: Vault, disk: Path, old: str, new: str) -> list[str]:
        """Notes (chemins canoniques) d'un dossier à renommer. Refuse si une seule n'est pas déplaçable par ce
        jeton, ou si le nouveau chemin ferait sortir (ou entrer) un contenu d'une exclusion ou d'un chemin
        interdit à un autre jeton."""
        refused = OpError(
            "forbidden",
            "Renommage refusé : ce dossier contient des éléments hors de tes droits (à faire par un humain).",
        )
        denies = [json.loads(t["path_deny"] or "[]") for t in self.svc.tokens.list() if t["status"] != "revoked"]
        denies = [paths.source_patterns(target.name, d) for d in denies if d]
        excludes = target.excludes()
        out = []
        for dirpath, dirnames, filenames in os.walk(disk, followlinks=False):
            sub = os.path.relpath(dirpath, disk)
            sub = "" if sub == "." else "/" + paths.nfc(sub)
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if paths.dir_excluded(old + sub, excludes) or paths.dir_excluded(new + sub, excludes):
                raise refused
            if policy.in_hidden_dir(p.scope, target.canon(old + sub)):  # E94 : même réponse, rien de plus
                raise refused
            for f in filenames:
                if f.startswith(".") or not f.lower().endswith(".md"):
                    continue
                a, b = f"{old}{sub}/{paths.nfc(f)}", f"{new}{sub}/{paths.nfc(f)}"
                if paths.excluded_reason(a, excludes) or paths.excluded_reason(b, excludes):
                    raise refused
                for deny in denies:
                    if paths.glob_any(a, deny, ignore_case=True) and not paths.glob_any(b, deny, ignore_case=True):
                        raise refused
                rel = target.canon(a)
                try:
                    nf = target.read_disk(rel, Path(dirpath) / f)
                except (paths.PathError, FileTooLarge):
                    raise refused from None
                if (
                    not policy.write_access(p.scope, nf.facts(), "move").allowed
                    or not policy.path_in_scope(p.scope, target.canon(b)).allowed
                ):
                    raise refused
                out.append(rel)
        return sorted(out)

    # -- modèles et projets (E84) ------------------------------------------------------------------
    def _template(self, p: Principal, name: object) -> NoteFile:
        """Note modèle, lue avec les droits du jeton (aucun passe-droit)."""
        n = strip_md(_str_arg("name", name, max_len=200, single_line=True).strip())
        path = f"{self.svc.runtime.templates_dir()}/{n}.md"
        if "/" in n:
            raise OpError("invalid_argument", "name : nom du modèle seul, sans dossier.")
        try:
            return self._visible(p, path)
        except OpError as e:
            raise OpError(e.code, f"Modèle introuvable ou non autorisé : « {path} » ({_TEMPLATE_HINT}).") from None

    def get_template(self, p: Principal, name: object) -> OpResult:
        nf = self._template(p, name)
        out = self._summary(p, nf)
        out["frontmatter"] = jsonable(policy.public_frontmatter(nf.parsed.frontmatter or {}))
        out["content"] = nf.parsed.body
        out["placeholders"] = sorted({m.group(1) for m in _VAR.finditer(nf.text or "")})
        return OpResult(out, reads=[nf.rel], touched=[nf.rel])

    def _domain_folder(self, raw: object, root: str, visible: dict[str, Any]) -> tuple[str, list[str]]:
        """(dossier du domaine, domaines existants visibles). Memento fait foi (E92) : tout nom utilisable comme
        dossier est accepté ; un dossier qui ne diffère que par la casse ou les accents est réutilisé."""
        dom = paths.nfc(_str_arg("domain", raw, max_len=100, single_line=True).strip())
        if dom != safe_filename(dom):
            raise OpError("invalid_argument", "domain : caractères interdits dans un nom de dossier.")
        known = sorted(
            f[len(root) + 1 :] for f in visible if f.startswith(root + "/") and "/" not in f[len(root) + 1 :]
        )
        same = [d for d in known if _fold(d) == _fold(dom)]
        return (dom if dom in same or not same else same[0]), known

    def create_project(
        self, p: Principal, domain: object, name: object, memento_id: object, areas: object, request_id: str
    ) -> OpResult:
        """Dossier ``<root>/<domaine>/<nom>`` et ses trois notes, à partir des modèles : tout ou rien."""
        root, visible = self.svc.runtime.projects_root(), self._visible_folders(p)
        dom, domains = self._domain_folder(domain, root, visible)
        nm = paths.nfc(_str_arg("name", name, max_len=PROJECT_NAME_MAX, single_line=True).strip())
        if nm != safe_filename(nm):
            raise OpError("invalid_argument", "name : caractères interdits dans un nom de dossier.")
        mid = _str_arg("memento_id", memento_id, max_len=100, required=False, single_line=True).strip() or None
        area_names = areas or []
        if not isinstance(area_names, list) or len(area_names) > 50:
            raise OpError("invalid_argument", "areas : liste de 50 noms au plus.")
        area_links = []
        for a in area_names:
            a = _str_arg("areas", a, max_len=200, single_line=True).strip()
            area_links.append(a if a.startswith("[[") else f"[[{a}]]")
        if "tree" not in p.scope.caps:
            raise OpError("forbidden", "Créer un projet crée un dossier : capacité Arborescence requise.")
        dest = f"{root}/{dom}/{nm}"
        target = self.svc.vault.primary
        to_create, _ = self._target_folder(p, target, dest, visible)
        if not to_create:
            raise OpError("conflict", f"Le dossier du projet existe déjà : {dest}.")
        category = self._category_for_new(p, dest)
        now, status = fm_now(), "active" if mid else "idea"
        names: dict[str, str] = {"": nm} | {suffix: nm + suffix for suffix, _t, _k in PROJECT_NOTES}
        values: dict[str, Any] = {
            **dict.fromkeys(("name", "nom", "title", "titre", "project", "projet"), nm),
            **dict.fromkeys(("domain", "domaine"), dom),
            **dict.fromkeys(("status", "statut"), status),
            "memento_id": mid or "",
            "areas": area_links,
            "date": now.split(" ")[0],
            "time": now.split(" ")[1],
        }
        unknown: set[str] = set()
        drafts: list[tuple[str, str, bytes]] = []
        reads = []
        for suffix, tpl_name, kind in PROJECT_NOTES:
            tpl = self._template(p, tpl_name)
            reads.append(tpl.rel)
            fields = self._project_fields(tpl, values, unknown)
            fields = {"title": names[suffix]} | fields | {"title": names[suffix]}
            fields.setdefault("type", kind)
            known = {"domain": dom, "status": status, "memento_id": mid, "areas": area_links}
            for k, v in known.items():
                if k in fields or suffix == "":
                    fields[k] = v
            if mid is None:
                fields.pop("memento_id", None)
            fields["projects"] = fields.get("projects") or [nm]
            d = policy.frontmatter_update(fields, self._extra_protected(), types=policy.NOTE_TYPES)
            if not d.allowed:
                raise OpError("invalid_argument", f"Modèle « {tpl_name} » : {d.reason}.")
            if p.scope.projects_allow is not None and not set(fields["projects"]) & p.scope.projects_allow:
                raise OpError("forbidden", "Ce projet n'est pas dans les projets autorisés de ce jeton.")
            note_id = new_id()
            body = self._fill(tpl.parsed.body, values, unknown).lstrip("\r\n")
            data = fmod.render_new(fields | self._kura_fields(p, note_id, now, category), body).encode("utf-8")
            if len(data) > MAX_NOTE_BYTES:
                raise OpError("invalid_argument", "La note dépasserait la taille maximale.")
            rel = f"{dest}/{names[suffix]}.md"
            try:
                paths.check_note_path(rel, p.scope.exclude)
            except paths.PathError:
                raise OpError("invalid_argument", "name inutilisable comme nom de fichier.") from None
            drafts.append((rel, note_id, data))
        folder_disk = self._make_folders(p, target, dest, to_create)
        created: list[Path] = []
        try:
            for rel, _i, data in drafts:
                created.append(target.create_exclusive(folder_disk, rel.rsplit("/", 1)[-1], data))
        except OSError as e:
            for d_ in created:
                with contextlib.suppress(OSError):
                    os.unlink(d_)
            for folder in reversed(to_create):  # un dossier que Kura vient de créer, et seulement s'il est vide
                with contextlib.suppress(OSError, paths.PathError):
                    os.rmdir(paths.safe_resolve(target.root, target.local(folder), expect="dir"))
                    self.svc.indexer.dirs = self.svc.indexer.dirs - {folder}
                    self.svc.db.execute("DELETE FROM change_log WHERE kind='folder_created' AND path=?", (folder,))
            raise OpError("internal", "Création du projet impossible : rien n'a été gardé.") from e
        notes = []
        for (rel, note_id, _d), disk in zip(drafts, created, strict=True):
            nf = target.read_disk(rel, disk)
            self.svc.indexer.index_note(nf)
            notes.append({"path": rel, "id": note_id, "etag": nf.etag, "obsidian_uri": self._obsidian_uri(rel)})
        sha, warning = self.svc.git_for(dest).commit_agent_write(
            created[0],
            token_name=p.name,
            token_id=p.token_id,
            tool="create_project",
            request_id=request_id,
            others=tuple(created[1:]),
        )
        out: dict[str, Any] = {
            "folder": dest,
            "domain": dom,
            "domain_created": dom not in domains,
            "notes": notes,
            "status": status,
            "category": category,
            "obsidian_uri": notes[0]["obsidian_uri"],
            "commit": sha,
        }
        guidance = []
        if dom not in domains:
            guidance.append(
                f"Nouveau dossier de domaine créé : « {dom} » (déjà présents : {', '.join(domains) or 'aucun'}). "
                "Vérifie que c'est le nom exact du domaine dans Memento ; sinon, signale-le à l'utilisateur."
            )
        if unknown:
            guidance.append(f"Champs des modèles laissés tels quels : {', '.join(sorted(unknown))}.")
        if category is None:
            guidance.append("Notes non classées : le classifier leur attribuera une catégorie (C1).")
        if guidance:
            out["guidance"] = guidance
        if warning:
            out["warning"] = warning
        return OpResult(out, reads=reads, touched=[r for r, _i, _d in drafts], commit=sha)

    @staticmethod
    def _fill(text: str, values: dict[str, Any], unknown: set[str]) -> str:
        def one(m: re.Match[str]) -> str:
            v = values.get(_var_key(m.group(1)))
            if v is None:
                unknown.add(m.group(0))
                return m.group(0)
            return ", ".join(v) if isinstance(v, list) else str(v)

        return _VAR.sub(one, text)

    def _project_fields(self, tpl: NoteFile, values: dict[str, Any], unknown: set[str]) -> dict[str, Any]:
        """Front matter du modèle, {{…}} remplacés, sans les champs gardés par Kura."""
        extra = self._extra_protected()
        out: dict[str, Any] = {}
        for k, v in (tpl.parsed.frontmatter or {}).items():
            if policy.is_protected(k, extra):
                continue
            if isinstance(v, str):
                out[k] = self._fill(v, values, unknown)
            elif isinstance(v, list):
                items = [self._fill(x, values, unknown) if isinstance(x, str) else x for x in v]
                out[k] = [x for x in items if x not in ("", None)]
            else:
                out[k] = jsonable(v)
        for k in ("tags", "projects"):  # clé vide dans le modèle = liste vide
            if k in out and not isinstance(out[k], list):
                out[k] = _flat(out[k])
        return out

    def list_projects(
        self, p: Principal, area: object = None, status: object = None, archives: object = False
    ) -> OpResult:
        """Projets visibles (notes ``type: project``), filtrés par Area du champ ``areas`` (E88). Archives
        exclues sauf ``archives`` vrai (E98, choix de l'appel) ; chaque projet dit s'il est archivé."""
        want = _str_arg("area", area, max_len=200, required=False, single_line=True).strip()
        st = _str_arg("status", status, max_len=100, required=False, single_line=True).strip()
        if not isinstance(archives, bool):
            raise OpError("invalid_argument", "archives : booléen attendu.")
        where, params = self._scope_sql(p)
        globs = dumps(list(self.svc.runtime.archive_dirs()))
        items = []
        for path, title, stat, domain, raw, archived in self.svc.db.fetchall(
            "SELECT n.path, n.title, n.status, n.domain, n.frontmatter_json, kura_archived(?, n.path) FROM notes n "  # noqa: S608
            f"WHERE n.type = 'project' AND {where} ORDER BY n.path",
            [globs, *params],
        ):
            if archived and not archives:
                continue
            fm = json.loads(raw or "{}")
            areas = _flat(fm.get("areas"))
            if (want and _area_key(want) not in {_area_key(a) for a in areas}) or (st and stat != st):
                continue
            items.append(
                {
                    "path": path,
                    "folder": folder_of(path),
                    "title": title,
                    "status": stat,
                    "domain": domain,
                    "memento_id": fm.get("memento_id"),
                    "areas": areas,
                    "archived": bool(archived),
                }
            )
        return OpResult({"projects": items[:MAX_PROJECTS], "count": len(items), "truncated": len(items) > MAX_PROJECTS})

    # -- diagnostic (E87) ------------------------------------------------------------------------------
    def git_status(self, p: Principal) -> OpResult:
        """Commits git en attente : détail pour les notes visibles ou écrites par ce jeton, sinon un nombre."""
        where, params = self._scope_sql(p)
        pending, hidden = [], 0
        for r in self.svc.db.fetchall("SELECT * FROM git_pending ORDER BY id"):
            path = paths.join_source(r["source"], r["path"])
            seen = r["token_id"] == p.token_id or self.svc.db.scalar(
                f"SELECT 1 FROM notes n WHERE n.path = ? AND {where}",  # noqa: S608
                [path, *params],
            )
            if not seen:
                hidden += 1
                continue
            pending.append(
                {
                    "path": path,
                    "tool": r["tool"],
                    "since": r["ts"],
                    "attempts": r["attempts"],
                    "last_error": r["last_error"],
                    "request_id": r["request_id"],
                }
            )
        retries = [g.last_retry for g in self.svc.gits.values() if g.last_retry]
        return OpResult(
            {
                "enabled": self.svc.settings.git.enabled,
                "pending": pending,
                "pending_hidden": hidden,
                "last_retry": max(retries) if retries else None,
                "rule": "Les notes en attente sont bien écrites : seul leur commit manque. Kura réessaie toutes les "
                "5 minutes ; inutile de refaire l'écriture. pending_hidden : commits de notes que tu ne vois pas.",
            }
        )
