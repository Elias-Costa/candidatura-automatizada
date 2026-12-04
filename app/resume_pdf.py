from collections.abc import Sequence
from html import escape
from io import BytesIO

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate

from app.resume_generation import ResumeClaim


def render_resume_pdf(claims: Sequence[ResumeClaim]) -> bytes:
    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, title="Currículo")
    heading = ParagraphStyle("ResumeHeading", fontName="Helvetica-Bold", fontSize=22, leading=27, spaceAfter=20)
    body = ParagraphStyle("ResumeBody", fontName="Helvetica", fontSize=11, leading=16, spaceAfter=10)
    paragraphs = [Paragraph("Currículo", heading)]
    paragraphs.extend(Paragraph(escape(claim.text, quote=False), body) for claim in claims)
    document.build(paragraphs)
    return output.getvalue()
