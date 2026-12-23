"""Build small PDFs for tests without extra dependencies."""

from __future__ import annotations


def text_pdf(lines: list[str]) -> bytes:
    """A one-page PDF with a real text layer (Helvetica)."""
    ops = ["BT", "/F1 14 Tf", "72 740 Td", "18 TL"]
    for line in lines:
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({escaped}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def scanned_pdf(lines: list[str]) -> bytes:
    """An image-only PDF (no text layer), like a phone scan. macOS only."""
    import Quartz
    from Foundation import NSData, NSMutableData
    from insurance_agent.intake import _render_page

    source = text_pdf(lines)
    provider = Quartz.CGDataProviderCreateWithCFData(
        NSData.dataWithBytes_length_(source, len(source))
    )
    page = Quartz.CGPDFDocumentGetPage(Quartz.CGPDFDocumentCreateWithProvider(provider), 1)
    image = _render_page(page)
    data = NSMutableData.data()
    box = Quartz.CGRectMake(0, 0, 612, 792)
    ctx = Quartz.CGPDFContextCreate(Quartz.CGDataConsumerCreateWithCFData(data), box, None)
    Quartz.CGContextBeginPage(ctx, box)
    Quartz.CGContextDrawImage(ctx, box, image)
    Quartz.CGContextEndPage(ctx)
    Quartz.CGPDFContextClose(ctx)
    return bytes(data)


def form_pdf(lines: list[str], fields: dict[str, str]) -> bytes:
    """A text PDF plus filled AcroForm text fields. macOS only."""
    import Quartz
    from Foundation import NSData

    source = text_pdf(lines)
    document = Quartz.PDFDocument.alloc().initWithData_(
        NSData.dataWithBytes_length_(source, len(source))
    )
    page = document.pageAtIndex_(0)
    for index, (name, value) in enumerate(fields.items()):
        widget = Quartz.PDFAnnotation.alloc().initWithBounds_forType_withProperties_(
            Quartz.CGRectMake(72, 400 - 30 * index, 200, 20),
            Quartz.PDFAnnotationSubtypeWidget,
            None,
        )
        widget.setWidgetFieldType_(Quartz.PDFAnnotationWidgetSubtypeText)
        widget.setFieldName_(name)
        widget.setWidgetStringValue_(value)
        page.addAnnotation_(widget)
    return bytes(document.dataRepresentation())
