"""Scoped document operations executed by the orchestrator, without arbitrary shell access."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
OFFICIAL_DOCUMENT_HOSTS = frozenset(
    {
        "canada.ca",
        "www.canada.ca",
        "ircc.canada.ca",
        "www.ircc.canada.ca",
        "www.fct-cf.ca",
        "www.fct-cf.gc.ca",
        "www-u.fct-cf.gc.ca",
        "laws-lois.justice.gc.ca",
    }
)


def current_time() -> dict:
    now = datetime.now(UTC)
    return {
        "utc": now.isoformat(),
        "local": now.astimezone().isoformat(),
        "date_utc": now.date().isoformat(),
        "date_local": now.astimezone().date().isoformat(),
    }


def validate_document_url(url: str) -> str:
    """GET-only public official sources; never accept credentials, case-data queries or local APIs."""
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or u.hostname not in OFFICIAL_DOCUMENT_HOSTS
        or u.port not in (None, 443)
        or u.username
        or u.password
        or u.query
        or u.fragment
    ):
        raise ValueError(
            "PDF download requires an official HTTPS URL without credentials or query/fragment"
        )
    return url


def _reader(path: Path):
    from pypdf import PdfReader

    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ValueError("PDF exceeds 25 MiB")
    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError(
            "PDF requires a password; no decryption was attempted beyond the empty password"
        )
    return reader


def _acroform(reader):
    root = reader.trailer["/Root"]
    return root["/AcroForm"].get_object() if "/AcroForm" in root else {}


def _is_original(p: Path) -> bool:
    """Downloaded / supplied originals are never overwritten; working outputs may be refilled."""
    return any(part in ("downloads", "input") for part in p.parts)


def _nonempty(fields: dict) -> dict:
    out = {}
    for name, f in fields.items():
        v = str(f.get("/V", "") or "")
        if v and v != "/Off":
            out[name] = v
    return dict(list(out.items())[:300])


def _options(field):
    values = field.get("/_States_", field.get("/Opt", []))
    return [str(value[0] if isinstance(value, (list, tuple)) else value) for value in values]


# ---- XFA (IRCC / USCIS forms carry an XFA data layer, often next to AcroForm fields) ----
def _xfa_streams(root) -> dict:
    """{part name: stream object} of the /XFA array (a single-stream XFA is returned as 'xdp')."""
    acro = root.get("/AcroForm")
    xfa = acro.get_object().get("/XFA") if acro else None
    if xfa is None:
        return {}
    xfa = xfa.get_object()
    if not isinstance(xfa, list):
        return {"xdp": xfa}
    return {str(xfa[i]): xfa[i + 1].get_object() for i in range(0, len(xfa) - 1, 2)}


def _xml(stream):
    from xml.etree import ElementTree as ET

    return ET.fromstring(stream.get_data())


def _tag(el) -> str:
    return el.tag.split("}")[-1]


def _data_root(datasets):
    """The form's data element (the first child of xfa:data)."""
    data = next((el for el in datasets if _tag(el) == "data"), None)
    return next(iter(data), None) if data is not None else None


def _leaves(node, prefix=""):
    """(path, element) for every data value: tag path from the form root, with [i] only when
    siblings share the tag (e.g. page1/SectionB/Child[2]/ChildName)."""
    counts: dict[str, int] = {}
    for child in node:
        counts[_tag(child)] = counts.get(_tag(child), 0) + 1
    seen: dict[str, int] = {}
    for child in node:
        t = _tag(child)
        i = seen.get(t, 0)
        seen[t] = i + 1
        name = f"{t}[{i}]" if counts[t] > 1 else t
        path = f"{prefix}/{name}" if prefix else name
        if len(child):
            yield from _leaves(child, path)
        else:
            yield path, child


def _captions(template) -> dict[str, list[str]]:
    """Field name -> captions in template order (labels help map facts to fields)."""
    out: dict[str, list[str]] = {}
    for el in template.iter():
        if _tag(el) != "field" or not el.get("name"):
            continue
        cap = next((c for c in el if _tag(c) == "caption"), None)
        text = " ".join(t.strip() for t in cap.itertext() if t.strip()) if cap is not None else ""
        out.setdefault(el.get("name"), []).append(text[:160])
    return out


def _on_values(template) -> dict[str, list[str]]:
    """Checkbox field name -> its 'on' data value per occurrence (first <items> entry)."""
    out: dict[str, list[str]] = {}
    for el in template.iter():
        if _tag(el) != "field" or not el.get("name"):
            continue
        items = next((c for c in el if _tag(c) == "items"), None)
        vals = [(t.text or "").strip() for t in items] if items is not None else []
        out.setdefault(el.get("name"), []).append(vals[0] if vals else "")
    return out


def _acro_leaf(name: str) -> tuple[str, int]:
    last = name.split(".")[-1]
    base, _, idx = last.partition("[")
    return base, int(idx.rstrip("]") or 0) if idx else 0


def _sync_datasets(datasets, template, values: dict[str, str], all_fields: list[str]) -> list[str]:
    """Copy AcroForm values into the XFA data (hybrid forms show the XFA layer in Acrobat).
    Matching is by leaf name and position; returns the data paths that were set."""
    root = _data_root(datasets)
    if root is None:
        return []
    by_tag: dict[str, list] = {}
    for _path, el in _leaves(root):
        by_tag.setdefault(_tag(el), []).append(el)
    on = _on_values(template) if template is not None else {}
    synced = []
    for name, value in values.items():
        base, _ = _acro_leaf(name)
        elems = by_tag.get(base, [])
        if not elems:  # data nodes are created on first save; flat binding by name
            from xml.etree import ElementTree as ET

            elems = by_tag[base] = [ET.SubElement(root, base)]
        same = [n for n in all_fields if _acro_leaf(n)[0] == base]
        pos = same.index(name) if name in same else 0
        checkbox = value.startswith("/") or value == "Off"
        if checkbox:
            ons = on.get(base, [])
            on_value = (ons[pos] if pos < len(ons) else "") or value.lstrip("/")
            if len(elems) == 1 and len(same) > 1:  # an exclusive group stored as one value
                if value not in ("/Off", "Off"):
                    elems[0].text = on_value
                    synced.append(base)
                continue
            text = "" if value in ("/Off", "Off") else on_value
        else:
            text = value
        if pos < len(elems):
            elems[pos].text = text
            synced.append(f"{base}[{pos}]")
    return synced


def _set_stream(stream, element) -> None:
    from xml.etree import ElementTree as ET

    stream.set_data(ET.tostring(element, encoding="utf-8"))


class DocumentTools:
    """Mixin using Toolbox's existing readable/writable path checks and background job queue."""

    def make_directory(self, run_id: str, path: str) -> dict:
        p = self.writable(run_id, path)
        p.mkdir(parents=True, exist_ok=True)
        return {"path": str(p), "created": True}

    def search_file(self, run_id: str, path: str, query: str, max_matches: int = 50) -> dict:
        if not query or len(query) > 2000:
            raise ValueError("Use a nonempty literal query of at most 2000 characters")
        p = self.readable(run_id, path)
        if p.stat().st_size > MAX_DOCUMENT_BYTES:
            raise ValueError("Text file exceeds 25 MiB")
        if p.suffix.lower() == ".pdf":
            raise ValueError("Use inspect_pdf for PDFs")
        cap = min(max(max_matches, 1), 100)
        matches = []
        with p.open(errors="replace") as stream:
            for line_no, line in enumerate(stream, 1):
                if query.casefold() in line.casefold():
                    matches.append({"line": line_no, "text": line.rstrip()[:2000]})
                    if len(matches) > cap:
                        break
        return {"path": str(p), "matches": matches[:cap], "truncated": len(matches) > cap}

    def download_document(self, run_id: str, url: str, path: str) -> dict:
        """Download original PDF atomically; every redirect is checked before making its GET."""
        dest = self.writable(run_id, path)
        if dest.suffix.lower() != ".pdf":
            raise ValueError("Output must have .pdf extension")
        provenance = self.writable(run_id, str(dest) + ".provenance.json")
        validate_document_url(url)
        original = url
        raw = bytearray()
        with httpx.Client(timeout=40, follow_redirects=False, trust_env=False) as client:
            for _ in range(6):
                validate_document_url(url)
                with client.stream("GET", url) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["location"])
                        continue
                    response.raise_for_status()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > MAX_DOCUMENT_BYTES:
                            raise ValueError("PDF download exceeds 25 MiB")
                    break
            else:
                raise ValueError("Too many redirects")
        if not raw.startswith(b"%PDF-"):
            raise ValueError("Response is not a PDF; no file was saved")
        metadata = {
            "path": str(dest),
            "requested_url": original,
            "url": url,
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "retrieved_at": current_time()["utc"],
            "official_validation": False,
        }
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            tmp.write(raw)
            temporary = Path(tmp.name)
        try:
            os.replace(temporary, dest)
            provenance.write_text(json.dumps(metadata, indent=2))
        finally:
            temporary.unlink(missing_ok=True)
        return metadata

    def inspect_pdf(self, run_id: str, path: str, max_pages: int = 5) -> dict:
        p = self.readable(run_id, path)
        reader = _reader(p)
        acro = _acroform(reader)
        fields = reader.get_fields() or {}
        return {
            "path": str(p),
            "pages": len(reader.pages),
            "encrypted": reader.is_encrypted,
            "xfa": "/XFA" in acro,
            "official_validation": False,
            "fields": {
                name: {
                    "type": str(f.get("/FT", "")),
                    "value": str(f.get("/V", "")),
                    "flags": int(f.get("/Ff", 0)),
                    "options": _options(f)[:100],
                    "label": str(f.get("/TU", ""))[:300],  # the form's own description of the field
                }
                for name, f in list(fields.items())[:500]
            },
            "fields_truncated": len(fields) > 500,
            "text": "\n".join(
                (p.extract_text() or "") for p in list(reader.pages)[: min(max(max_pages, 1), 20)]
            )[:20000],
            "retrieved_at": current_time()["utc"],
            "note": "XFA rendering, signatures and official barcode validation require a suitable external validator.",
        }

    def fill_pdf(self, run_id: str, path: str, output: str, fields: dict[str, str]) -> dict:
        """Fill supported AcroForm text/choice/checkbox fields and verify stored values by rereading."""
        from pypdf import PdfReader, PdfWriter

        source, dest = self.readable(run_id, path), self.writable(run_id, output)
        if dest.suffix.lower() != ".pdf" or (source == dest and _is_original(source)):
            raise ValueError("Write a separate .pdf output; the original must be preserved")
        if not fields or any(not isinstance(v, str) for v in fields.values()):
            raise ValueError("Provide a nonempty mapping of exact PDF field names to string values")
        reader = _reader(source)
        known = reader.get_fields() or {}
        hybrid = "/XFA" in _acroform(reader)
        if hybrid and not any(f.get("/FT") for f in known.values()):
            raise ValueError("XFA-only form: use fill_xfa with the data paths from inspect_xfa")
        if hybrid and "datasets" not in _xfa_streams(reader.trailer["/Root"]):
            raise ValueError(
                "XFA form without a readable datasets part: its XFA data cannot be kept in step; "
                "no PDF was written"
            )
        if set(fields) - set(known):
            raise ValueError("Unknown PDF fields: " + ", ".join(sorted(set(fields) - set(known))))
        if any(f.get("/FT") == "/Sig" and f.get("/V") for f in known.values()):
            raise ValueError("Refusing to invalidate an existing digital signature")
        script_locked: list[str] = []
        paired: dict[str, str] = {}  # choice fields with (export, display) pairs: set /V directly
        for name, value in fields.items():
            f = known[name]
            flags = int(f.get("/Ff", 0))
            if f.get("/FT") not in ("/Tx", "/Ch", "/Btn"):
                raise ValueError(f"Unsupported PDF field: {name}")
            if flags & 1:
                if not hybrid:
                    raise ValueError(f"Unsupported/read-only PDF field: {name}")
                # hybrid forms ship script-controlled fields read-only in the AcroForm layer
                script_locked.append(name)
            if f.get("/FT") == "/Btn" and (flags & ((1 << 15) | (1 << 16))):
                raise ValueError(f"Radio/push button is unsupported: {name}")
            options = _options(f)
            if f.get("/FT") == "/Ch" and any(
                isinstance(x, (list, tuple)) for x in f.get("/Opt", [])
            ):
                # (export, display) pairs, e.g. US state lists: store the export value
                pairs = [(str(x[0]), str(x[1])) for x in f["/Opt"] if isinstance(x, (list, tuple))]
                by_display = {d.strip(): e for e, d in pairs}
                exports = {e.strip(): e for e, _ in pairs}
                value = exports.get(value.strip()) or by_display.get(value.strip()) or value
                fields[name] = value
                paired[name] = value
                options = [e for e, _ in pairs]
            if options and value not in options:
                raise ValueError(
                    f"Unsupported option for {name}: {value}. Allowed: " + ", ".join(options[:60])
                )
        writer = PdfWriter(clone_from=reader)
        plain = {k: v for k, v in fields.items() if k not in paired}
        for page in writer.pages:
            if page.get("/Annots") and plain:
                writer.update_page_form_field_values(page, plain, auto_regenerate=False)
        if paired:
            from pypdf.generic import NameObject, TextStringObject

            def qualified(obj) -> str:
                parts = []
                while obj is not None:
                    if "/T" in obj:
                        parts.append(str(obj["/T"]))
                    obj = obj.get("/Parent")
                    obj = obj.get_object() if obj is not None else None
                return ".".join(reversed(parts))

            for page in writer.pages:
                for ref in page.get("/Annots") or []:
                    annot = ref.get_object()
                    target = annot if "/T" in annot else annot.get("/Parent")
                    target = target.get_object() if target is not None else None
                    if target is not None and qualified(target) in paired:
                        target[NameObject("/V")] = TextStringObject(paired[qualified(target)])
        synced: list[str] = []
        if hybrid:
            parts = _xfa_streams(writer._root_object)
            if "datasets" in parts:
                datasets = _xml(parts["datasets"])
                template = _xml(parts["template"]) if "template" in parts else None
                synced = _sync_datasets(datasets, template, fields, list(known))
                _set_stream(parts["datasets"], datasets)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temporary = dest.parent / f".filled-{uuid.uuid4().hex}.pdf"
        try:
            writer.write(temporary)
            actual = PdfReader(temporary).get_fields() or {}
            mismatches = [
                name
                for name, value in fields.items()
                if str(actual.get(name, {}).get("/V", "")) != value
            ]
            if mismatches:
                raise ValueError("PDF readback failed for: " + ", ".join(mismatches))
            os.replace(temporary, dest)
        finally:
            temporary.unlink(missing_ok=True)
        saved = PdfReader(dest).get_fields() or {}
        return {
            "path": str(dest),
            "source": str(source),
            "filled_fields": sorted(fields),
            "readback_verified": True,
            # the whole output, not only this call's fields: values filled into an earlier output
            # are not carried over unless that output is the source of this call
            "all_nonempty_values": _nonempty(saved),
            "xfa_data_synced": synced if hybrid else None,
            "script_locked_fields_written": script_locked,
            "official_validation": False,
            "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
            "note": "Readback checks values only; visual layout, barcode, usage rights and government validation were not performed."
            + (
                " Hybrid form: XFA data updated to match by field name and position."
                if hybrid
                else ""
            ),
        }

    def inspect_xfa(self, run_id: str, path: str, max_fields: int = 600) -> dict:
        """The XFA data fields of a form: data path, current value and template caption."""
        p = self.readable(run_id, path)
        reader = _reader(p)
        parts = _xfa_streams(reader.trailer["/Root"])
        if "datasets" not in parts:
            return {"path": str(p), "xfa": bool(parts), "data_fields": [],
                    "note": "No XFA datasets part; use inspect_pdf / fill_pdf."}  # fmt: skip
        root = _data_root(_xml(parts["datasets"]))
        caps = _captions(_xml(parts["template"])) if "template" in parts else {}
        used: dict[str, int] = {}
        rows = []
        for dpath, el in _leaves(root) if root is not None else []:
            t = _tag(el)
            i = used.get(t, 0)
            used[t] = i + 1
            c = caps.get(t, [])
            rows.append({"path": dpath, "value": (el.text or "").strip(),
                         "caption": c[min(i, len(c) - 1)] if c else ""})  # fmt: skip
        acro = [n for n, f in (reader.get_fields() or {}).items() if f.get("/FT")]
        return {
            "path": str(p),
            "xfa": True,
            "form_root": _tag(root) if root is not None else None,
            "hybrid_acroform_fields": len(acro),
            "data_fields": rows[:max_fields],
            "data_fields_truncated": len(rows) > max_fields,
            "official_validation": False,
            "note": "Hybrid forms: prefer fill_pdf with AcroForm names (it keeps XFA data in step). "
            "XFA-only: fill_xfa with these data paths.",
        }

    def fill_xfa(self, run_id: str, path: str, output: str, fields: dict[str, str]) -> dict:
        """Write values into the XFA data at the given data paths (from inspect_xfa); the matching
        AcroForm widgets of a hybrid form are not changed. Readback verifies the stored data."""
        from pypdf import PdfReader, PdfWriter

        source, dest = self.readable(run_id, path), self.writable(run_id, output)
        if dest.suffix.lower() != ".pdf" or (source == dest and _is_original(source)):
            raise ValueError("Write a separate .pdf output; the original must be preserved")
        if not fields or any(not isinstance(v, str) for v in fields.values()):
            raise ValueError("Provide a nonempty mapping of XFA data paths to string values")
        writer = PdfWriter(clone_from=_reader(source))
        parts = _xfa_streams(writer._root_object)
        if "datasets" not in parts:
            raise ValueError("No XFA datasets in this PDF; use fill_pdf")
        datasets = _xml(parts["datasets"])
        root = _data_root(datasets)
        leaves = dict(_leaves(root)) if root is not None else {}
        unknown = sorted(set(fields) - set(leaves))
        if unknown:
            raise ValueError("Unknown XFA data paths: " + ", ".join(unknown[:20]))
        for k, v in fields.items():
            leaves[k].text = v
        _set_stream(parts["datasets"], datasets)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temporary = dest.parent / f".filled-{uuid.uuid4().hex}.pdf"
        try:
            writer.write(temporary)
            back_parts = _xfa_streams(PdfReader(temporary).trailer["/Root"])
            back = dict(_leaves(_data_root(_xml(back_parts["datasets"]))))
            bad = [k for k, v in fields.items() if (back[k].text or "") != v]
            if bad:
                raise ValueError("XFA readback failed for: " + ", ".join(bad))
            os.replace(temporary, dest)
        finally:
            temporary.unlink(missing_ok=True)
        return {
            "path": str(dest),
            "source": str(source),
            "filled_fields": sorted(fields),
            "readback_verified": True,
            "official_validation": False,
            "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
            "note": "XFA data written and read back. Layout, scripts, barcodes, usage rights and "
            "government validation were not performed; the output is an unsigned draft.",
        }
