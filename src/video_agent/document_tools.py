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


def _options(field):
    values = field.get("/_States_", field.get("/Opt", []))
    return [str(value[0] if isinstance(value, (list, tuple)) else value) for value in values]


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
        if source == dest or dest.suffix.lower() != ".pdf":
            raise ValueError("Write a separate .pdf output; the original must be preserved")
        if not fields or any(not isinstance(v, str) for v in fields.values()):
            raise ValueError("Provide a nonempty mapping of exact PDF field names to string values")
        reader = _reader(source)
        if "/XFA" in _acroform(reader):
            raise ValueError("XFA is unsupported; no PDF was written or validated")
        known = reader.get_fields() or {}
        if set(fields) - set(known):
            raise ValueError("Unknown PDF fields: " + ", ".join(sorted(set(fields) - set(known))))
        if any(f.get("/FT") == "/Sig" and f.get("/V") for f in known.values()):
            raise ValueError("Refusing to invalidate an existing digital signature")
        for name, value in fields.items():
            f = known[name]
            flags = int(f.get("/Ff", 0))
            if flags & 1 or f.get("/FT") not in ("/Tx", "/Ch", "/Btn"):
                raise ValueError(f"Unsupported/read-only PDF field: {name}")
            if f.get("/FT") == "/Btn" and (flags & ((1 << 15) | (1 << 16))):
                raise ValueError(f"Radio/push button is unsupported: {name}")
            if f.get("/FT") == "/Ch" and any(
                isinstance(x, (list, tuple)) for x in f.get("/Opt", [])
            ):
                raise ValueError(
                    f"Choice display/export pairs require an external appearance renderer: {name}"
                )
            options = _options(f)
            if options and value not in options:
                raise ValueError(f"Unsupported option for {name}: {value}")
        writer = PdfWriter(clone_from=reader)
        for page in writer.pages:
            if page.get("/Annots"):
                writer.update_page_form_field_values(page, fields, auto_regenerate=False)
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
        return {
            "path": str(dest),
            "source": str(source),
            "filled_fields": sorted(fields),
            "readback_verified": True,
            "official_validation": False,
            "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
            "note": "Readback checks values only; visual layout, XFA and government/barcode validation were not performed.",
        }
