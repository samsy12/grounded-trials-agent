from app.retrieval import BM25, format_evidence, select_evidence, split_passages
from app.schemas import EvidenceDoc


def doc(doc_id, title, body):
    return EvidenceDoc(
        id=doc_id, source="clinicaltrials.gov", title=title, url=f"https://example.org/{doc_id}",
        text=f"Title: {title}\nStatus: Recruiting\nPhase: Phase 2\n{body}",
    )


def test_bm25_prefers_matching_passage():
    bm25 = BM25([["bladder", "cancer", "bcg"], ["kidney", "stone"], ["prostate", "cancer"]])
    scores = [bm25.score(["bcg", "bladder"], i) for i in range(3)]
    assert scores.index(max(scores)) == 0
    assert scores[1] == 0


def test_long_fields_are_split_but_keep_their_label():
    long_summary = "Summary: " + " ".join(f"Sentence number {i} about bladder cancer." for i in range(60))
    passages = split_passages(doc("NCT99000011", "Bladder trial", long_summary))
    summary_parts = [p.text for p in passages if p.text.startswith("Summary:")]
    assert len(summary_parts) > 1
    assert all(len(p) <= 650 for p in summary_parts)


def test_select_evidence_ranks_relevant_documents_first_and_keeps_headers():
    docs = [
        doc("NCT99000021", "Kidney cancer adjuvant study", "Summary: Adjuvant therapy after nephrectomy."),
        doc("NCT99000011", "Bladder cancer gene therapy", "Summary: Intravesical therapy for BCG-unresponsive disease."),
    ]
    shown = select_evidence("BCG-unresponsive bladder cancer trials", docs, top_k_docs=1)
    assert [s.doc.id for s in shown] == ["NCT99000011"]
    assert shown[0].passages[0].startswith("Title:")
    assert any("BCG-unresponsive" in p for p in shown[0].passages)


def test_select_evidence_falls_back_when_nothing_matches():
    docs = [doc(f"NCT9900000{i}", f"Study {i}", "Summary: Unrelated words.") for i in range(5)]
    assert len(select_evidence("zebrafish", docs)) == 3


def test_format_evidence_wraps_each_document():
    shown = select_evidence("bladder", [doc("NCT99000011", "Bladder study", "Summary: Bladder.")])
    block = format_evidence(shown)
    assert block.startswith('<evidence id="NCT99000011" source="clinicaltrials.gov">')
    assert block.endswith("</evidence>")
