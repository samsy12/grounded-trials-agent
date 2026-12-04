"""PubMed client using NCBI E-utilities.

API reference: https://www.ncbi.nlm.nih.gov/books/NBK25501/
"""

from __future__ import annotations

# Python's bundled expat parser limits entity expansion, which is enough for NCBI's XML.
import xml.etree.ElementTree as ET
from typing import Any, Protocol

from ..schemas import EvidenceDoc

EUTILS_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
MAX_ABSTRACT_CHARS = 3000


class Getter(Protocol):
    def get_json(self, url: str, params: dict | None = None) -> Any: ...

    def get_text(self, url: str, params: dict | None = None) -> str: ...


def _text(element: ET.Element | None) -> str:
    return " ".join("".join(element.itertext()).split()) if element is not None else ""


def parse_pubmed_xml(xml_text: str) -> list[EvidenceDoc]:
    root = ET.fromstring(xml_text)
    docs: list[EvidenceDoc] = []
    for record in root.iter("PubmedArticle"):
        pmid = _text(record.find("MedlineCitation/PMID"))
        article = record.find("MedlineCitation/Article")
        if not pmid.isdigit() or article is None:
            continue

        title = _text(article.find("ArticleTitle"))
        sections = []
        for part in article.findall("Abstract/AbstractText"):
            body = _text(part)
            if body:
                label = part.get("Label")
                sections.append(f"{label.capitalize()}: {body}" if label else body)
        abstract = " ".join(sections)[:MAX_ABSTRACT_CHARS]
        journal = _text(article.find("Journal/Title"))
        year = _text(article.find("Journal/JournalIssue/PubDate/Year")) or _text(
            article.find("Journal/JournalIssue/PubDate/MedlineDate")
        )[:4]
        author_nodes = article.findall("AuthorList/Author")
        authors = [
            f"{_text(a.find('LastName'))} {_text(a.find('Initials'))}".strip()
            for a in author_nodes[:3]
            if _text(a.find("LastName"))
        ]
        if len(author_nodes) > 3:
            authors.append("et al.")

        lines = [f"Title: {title or 'Untitled'}"]
        if journal or year:
            lines.append(f"Journal: {journal}" + (f" ({year})" if year else ""))
        if authors:
            lines.append(f"Authors: {', '.join(authors)}")
        lines.append(f"Abstract: {abstract}" if abstract else "Abstract: none available")

        docs.append(
            EvidenceDoc(
                id=f"PMID:{pmid}",
                source="pubmed",
                title=title or f"PubMed article {pmid}",
                url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                text="\n".join(lines),
                metadata={"year": year, "journal": journal},
            )
        )
    return docs


class PubMedClient:
    def __init__(
        self,
        http: Getter,
        email: str | None = None,
        api_key: str | None = None,
        tool: str = "grounded-trials-agent",
        base_url: str = EUTILS_URL,
    ):
        self.http = http
        self.email = email
        self.api_key = api_key
        self.tool = tool
        self.base_url = base_url.rstrip("/")

    def _params(self, **params: Any) -> dict[str, Any]:
        params["tool"] = self.tool
        if self.email:
            params["email"] = self.email
        if self.api_key:
            params["api_key"] = self.api_key
        return params

    def search(self, query: str, max_results: int = 5, min_year: int | None = None) -> list[EvidenceDoc]:
        query = (query or "").strip()
        if not query:
            raise ValueError("query is required")
        term = query[:300]
        if min_year:
            term = f"({term}) AND ({int(min_year)}:3000[dp])"
        found = self.http.get_json(
            f"{self.base_url}/esearch.fcgi",
            params=self._params(db="pubmed", term=term, retmax=max(1, min(int(max_results), 10)),
                                retmode="json", sort="relevance"),
        ) or {}
        ids = [i for i in found.get("esearchresult", {}).get("idlist", []) if str(i).isdigit()]
        if not ids:
            return []
        xml_text = self.http.get_text(
            f"{self.base_url}/efetch.fcgi",
            params=self._params(db="pubmed", id=",".join(ids), retmode="xml"),
        )
        return parse_pubmed_xml(xml_text)
