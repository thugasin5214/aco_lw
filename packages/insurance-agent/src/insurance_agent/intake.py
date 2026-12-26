"""Conservative text suggestions and optional on-device macOS Vision OCR."""

from __future__ import annotations

import re
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path

_LOCK = threading.Lock()
# Suggestions are never applied server-side. The user reviews source and destination first.
RULES = [
    ("profile.postal_code", r"postal(?:\s+code)?|邮编", "postal", "Postal code", "邮编"),
    (
        "profile.effective_date",
        r"effective(?:\s+date)?|start date|生效日期",
        "date",
        "Start date",
        "生效日期",
    ),
    (
        "profile.applicant.name",
        r"applicant(?: name)?|named insured|投保人(?:姓名)?",
        "text",
        "Applicant",
        "投保人",
    ),
    (
        "profile.home.address",
        r"property address|home address|房屋地址|住址",
        "text",
        "Property address",
        "房屋地址",
    ),
    (
        "profile.home.year_built",
        r"year built|built in|建造年份|建于",
        "year",
        "Year built",
        "建造年份",
    ),
    (
        "profile.home.area_sq_ft",
        r"square feet|area(?:\s*\(sq\.?\s*ft\.?\))?|面积",
        "number",
        "Area (sq ft)",
        "面积（平方英尺）",
    ),
    (
        "profile.home.roof_year",
        r"roof(?: replacement)? year|屋顶(?:更换)?年份",
        "year",
        "Roof year",
        "屋顶年份",
    ),
    (
        "profile.vehicles.0.year",
        r"vehicle year|car year|车辆年份",
        "year",
        "Vehicle 1 year",
        "车辆 1 年份",
    ),
    (
        "profile.vehicles.0.make",
        r"vehicle make|car make|make(?=\s*[:：=])|品牌",
        "text",
        "Vehicle 1 make",
        "车辆 1 品牌",
    ),
    (
        "profile.vehicles.0.model",
        r"vehicle model|car model|model(?=\s*[:：=])|型号",
        "text",
        "Vehicle 1 model",
        "车辆 1 型号",
    ),
    (
        "profile.vehicles.0.annual_km",
        r"annual (?:km|kilometres|kilometers|mileage)|年里程|每年(?:行驶)?公里",
        "number",
        "Vehicle 1 annual km",
        "车辆 1 年里程",
    ),
    (
        "profile.vehicles.0.commute_km",
        r"commute(?: km)?|通勤距离",
        "number",
        "Vehicle 1 commute km",
        "车辆 1 通勤公里",
    ),
    ("profile.drivers.0.age", r"driver age|age|年龄", "age", "Driver 1 age", "驾驶员 1 年龄"),
    ("profile.drivers.0.name", r"driver name|驾驶员姓名", "text", "Driver 1 name", "驾驶员 1 姓名"),
    (
        "scenario.auto.liability_cad",
        r"auto liability|车险责任(?:险)?限额",
        "number",
        "Auto liability CAD",
        "车险责任限额（加元）",
    ),
    (
        "scenario.auto.collision_deductible_cad",
        r"collision deductible|碰撞(?:险)?免赔额",
        "number",
        "Collision deductible CAD",
        "碰撞免赔额（加元）",
    ),
    (
        "scenario.auto.comprehensive_deductible_cad",
        r"comprehensive deductible|综合(?:险)?免赔额",
        "number",
        "Comprehensive deductible CAD",
        "综合险免赔额（加元）",
    ),
    (
        "scenario.home.liability_cad",
        r"home liability|房险责任(?:险)?限额",
        "number",
        "Home liability CAD",
        "房险责任限额（加元）",
    ),
    (
        "scenario.home.deductible_cad",
        r"home deductible|房险免赔额",
        "number",
        "Home deductible CAD",
        "房险免赔额（加元）",
    ),
    (
        "scenario.home.replacement_cost_cad",
        r"replacement cost|重置价值",
        "number",
        "Replacement cost CAD",
        "重置价值（加元）",
    ),
]


def _value(raw, kind):
    raw = raw.strip()
    if kind == "postal":
        m = re.search(
            r"\b[KLMNP]\d[ABCEGHJ-NPRSTV-Z]\s?\d[ABCEGHJ-NPRSTV-Z]\d\b", raw, re.IGNORECASE
        )
        return m[0].replace(" ", "").upper() if m else None
    if kind == "date":
        m = re.search(r"\b\d{4}[-/]\d{2}[-/]\d{2}\b", raw)
        if m:
            try:
                return date.fromisoformat(m[0].replace("/", "-")).isoformat()
            except ValueError:
                pass
        return None
    if kind in ("number", "year", "age"):
        # Do not guess units, prices per month, ranges, square metres or monetary shorthand.
        if re.search(
            r"\d\s*(?:万|million|[kKmM]\b)|\d\s*[-–]\s*\d|\bmiles?\b|公里以外|平方米|m²|sq\.?\s*m\b|/\s*mo|monthly",
            raw,
        ):
            return None
        m = re.fullmatch(
            r"\s*\$?\s*([\d,]+(?:\.\d+)?)\s*(?:CAD|km|kilometres|sq\.?\s*ft\.?|square feet|平方英尺|公里|岁|年|加元)?\s*",
            raw,
            re.IGNORECASE,
        )
        if not m:
            return None
        v = float(m[1].replace(",", ""))
        if not 0 <= v <= 10_000_000_000:
            return None
        if kind == "year" and not (1800 <= v <= date.today().year + 2 and v.is_integer()):
            return None
        if kind == "age" and not (16 <= v <= 110 and v.is_integer()):
            return None
        return int(v) if v.is_integer() else v
    return raw[:300] if raw else None


def suggest(text: str):
    candidates = {}
    lines = [s.strip() for s in re.split(r"[\n;；]", text) if s.strip()]
    for i, line in enumerate(lines):
        for path, labels, kind, en, zh in RULES:
            match = re.match(rf"^(?:{labels})\s*[:：=]?\s*(.*)$", line, re.IGNORECASE)
            if not match:
                continue
            raw = match[1].strip() or (lines[i + 1] if i + 1 < len(lines) else "")
            value = _value(raw, kind)
            if value is not None:
                candidates.setdefault(path, []).append(
                    {
                        "path": path,
                        "value": value,
                        "label": {"en": en, "zh": zh},
                        "source": line + ("\n" + raw if not match[1].strip() else ""),
                    }
                )
    suggestions, conflicts = [], []
    for path, entries in candidates.items():
        if len({str(x["value"]) for x in entries}) > 1:
            conflicts.append({"path": path, "label": entries[0]["label"], "sources": entries})
        else:
            suggestions.append(entries[0])
    return {
        "suggestions": suggestions,
        "conflicts": conflicts,
        "note": "Review every value and its units. Unrecognized facts are not filled.",
    }


MAX_PDF_PAGES = 20
_TEXT_LAYER_MIN = 40  # characters; below this a page is treated as scanned and OCR'd


def _vision_lines(handler) -> list[str]:
    import Vision

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    supported, _ = request.supportedRecognitionLanguagesAndReturnError_(None)
    languages = [x for x in ("en-US", "zh-Hans", "fr-FR") if x in supported]
    if languages:
        request.setRecognitionLanguages_(languages)
    success, _error = handler.performRequests_error_([request], None)
    if not success:
        raise ValueError("Vision could not read image")
    observations = sorted(
        request.results() or [],
        key=lambda x: (-round(x.boundingBox().origin.y, 2), x.boundingBox().origin.x),
    )
    return [str(o.topCandidates_(1)[0].string()) for o in observations if o.topCandidates_(1)]


def recognize_image(content: bytes) -> str:
    if sys.platform != "darwin":
        raise RuntimeError("local_ocr_unavailable")
    # The native bridge uses the installed OS frameworks; no compiler or cloud service.
    try:
        import objc
        import Quartz
        import Vision
        from Foundation import NSURL

        with (
            _LOCK,
            objc.autorelease_pool(),
            tempfile.TemporaryDirectory(prefix="insurance-ocr-") as temp,
        ):
            image = Path(temp) / "input-image"
            image.write_bytes(content)
            image.chmod(0o600)
            url = NSURL.fileURLWithPath_(str(image))
            source = Quartz.CGImageSourceCreateWithURL(url, None)
            if source is None:
                raise ValueError("Invalid image")
            info = Quartz.CGImageSourceCopyPropertiesAtIndex(source, 0, None)
            width = float(info.get(Quartz.kCGImagePropertyPixelWidth, 0))
            height = float(info.get(Quartz.kCGImagePropertyPixelHeight, 0))
            if width <= 0 or height <= 0 or width * height > 50_000_000:
                raise ValueError("Invalid image dimensions")
            handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, {})
            return "\n".join(_vision_lines(handler))[:20000]
    except Exception as exc:
        raise RuntimeError("local_ocr_failed") from exc


def _render_page(cg_page, scale: float = 2.0):
    """Rasterize one CGPDFPage on a white background for OCR."""
    import Quartz

    box = Quartz.CGPDFPageGetBoxRect(cg_page, Quartz.kCGPDFCropBox)
    width = max(1, min(int(box.size.width * scale), 5000))
    height = max(1, min(int(box.size.height * scale), 7000))
    space = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(
        None, width, height, 8, 0, space, Quartz.kCGImageAlphaPremultipliedLast
    )
    Quartz.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1)
    Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, width, height))
    Quartz.CGContextScaleCTM(ctx, width / box.size.width, height / box.size.height)
    Quartz.CGContextTranslateCTM(ctx, -box.origin.x, -box.origin.y)
    Quartz.CGContextDrawPDFPage(ctx, cg_page)
    return Quartz.CGBitmapContextCreateImage(ctx)


def recognize_pdf(content: bytes) -> str:
    """Read a PDF locally: text layer, filled form fields, and OCR for scanned pages."""
    if sys.platform != "darwin":
        raise RuntimeError("local_ocr_unavailable")
    try:
        import objc
        import Quartz
        import Vision
        from Foundation import NSData

        with _LOCK, objc.autorelease_pool():
            data = NSData.dataWithBytes_length_(content, len(content))
            document = Quartz.PDFDocument.alloc().initWithData_(data)
            if document is None:
                raise ValueError("Invalid PDF")
            if document.isLocked():
                raise PermissionError("pdf_locked")
            provider = Quartz.CGDataProviderCreateWithCFData(data)
            cg_document = Quartz.CGPDFDocumentCreateWithProvider(provider)
            parts = []
            for index in range(min(document.pageCount(), MAX_PDF_PAGES)):
                page = document.pageAtIndex_(index)
                text = str(page.string() or "").strip()
                fields = []
                for annotation in page.annotations() or []:
                    value = annotation.widgetStringValue()
                    name = annotation.fieldName()
                    if value and str(value).strip() and name:
                        fields.append(f"{name}: {value}")
                if len(text) < _TEXT_LAYER_MIN:
                    image = _render_page(Quartz.CGPDFDocumentGetPage(cg_document, index + 1))
                    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
                        image, {}
                    )
                    text = "\n".join(_vision_lines(handler))
                parts.append("\n".join([text, *fields]).strip())
            result = "\n\n".join(x for x in parts if x)
            if document.pageCount() > MAX_PDF_PAGES:
                result += f"\n\n[Only the first {MAX_PDF_PAGES} pages were read]"
            return result[:40000]
    except PermissionError as exc:
        raise RuntimeError("pdf_locked") from exc
    except Exception as exc:
        raise RuntimeError("local_ocr_failed") from exc


_AMOUNT = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?")
_PERIOD = [
    (
        "annual",
        re.compile(
            r"(/\s*(yr|year)|per year|annual|yearly|12[- ]month|/an|par an|年)", re.IGNORECASE
        ),
    ),
    ("monthly", re.compile(r"(/\s*mo|per month|monthly|par mois|月)", re.IGNORECASE)),
]


def quote_amounts(text: str):
    """Dollar amounts in recognized quote text, with the line each came from.

    Period is a hint read from the same line only; the user confirms the payable total.
    """
    found = []
    for line in text.splitlines():
        for m in _AMOUNT.finditer(line):
            value = f"{m[1].replace(',', '')}.{m[2] or '00'}"
            period = next((name for name, rx in _PERIOD if rx.search(line)), None)
            found.append({"amount_cad": value, "period_hint": period, "source": line.strip()[:300]})
    return found[:50]
