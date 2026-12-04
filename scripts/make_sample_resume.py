"""Generate a realistic sample resume PDF for demos and smoke tests.

Usage: python scripts/make_sample_resume.py [output.pdf]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data" / "sample_resume.pdf"

LINES = [
    ("AARAV SHARMA", 16, True),
    ("Senior Backend Engineer", 11.5, False),
    ("Pune, India  |  aarav.sharma@example.com  |  +91 98765 43210", 9.5, False),
    ("", 9.5, False),
    ("SUMMARY", 10.5, True),
    (
        "Backend engineer with 6 years of experience building Python services, event-driven pipelines",
        9.5,
        False,
    ),
    (
        "and retrieval-augmented search for fintech products. Owns features from schema design to",
        9.5,
        False,
    ),
    ("production monitoring and on-call.", 9.5, False),
    ("", 9.5, False),
    ("EXPERIENCE", 10.5, True),
    ("Senior Backend Engineer  |  Fintech Labs  |  2021 - Present", 10, True),
    (
        "- Led migration of 40 services to FastAPI and Docker on AWS, cutting p95 latency by 38%.",
        9.5,
        False,
    ),
    (
        "- Built a document search service with LangChain, OpenAI embeddings and a vector database",
        9.5,
        False,
    ),
    ("  serving 12k cited answers per day.", 9.5, False),
    (
        "- Introduced Kafka event contracts and Redis caching for the payments ledger.",
        9.5,
        False,
    ),
    ("Backend Engineer  |  Neighbourhood Tech  |  2019 - 2021", 10, True),
    (
        "- Built PostgreSQL-backed REST APIs in Python and Flask for a logistics marketplace.",
        9.5,
        False,
    ),
    ("- Automated deployments with GitHub Actions and Terraform on AWS.", 9.5, False),
    ("", 9.5, False),
    ("SKILLS", 10.5, True),
    (
        "Python, FastAPI, Flask, PostgreSQL, Redis, Kafka, Docker, Kubernetes, AWS, Terraform,",
        9.5,
        False,
    ),
    (
        "GitHub Actions, LangChain, RAG, embeddings, vector database, prompt engineering, pandas,",
        9.5,
        False,
    ),
    ("scikit-learn, git, unit testing, system design", 9.5, False),
    ("", 9.5, False),
    ("EDUCATION", 10.5, True),
    ("B.Tech in Computer Science, Pune Institute of Technology, 2019", 9.5, False),
    ("", 9.5, False),
    ("CERTIFICATIONS", 10.5, True),
    ("AWS Certified Solutions Architect - Associate (2023)", 9.5, False),
]


def build_pdf(path: Path) -> Path:
    import fitz  # PyMuPDF

    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4
    y = 60.0
    for text, size, bold in LINES:
        if y > 790:
            page = doc.new_page(width=595, height=842)
            y = 60.0
        if text:
            page.insert_text(
                (56, y),
                text,
                fontsize=size,
                fontname="hebo" if bold else "helv",
                color=(0.08, 0.09, 0.12),
            )
        y += size + 6 if text else 8
    doc.save(str(path))
    doc.close()
    return path


if __name__ == "__main__":
    out = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else DEFAULT_OUT
    print(f"wrote {build_pdf(out)}")
