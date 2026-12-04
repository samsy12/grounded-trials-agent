# Verified plain-language summaries of urologic oncology clinical trials: a pilot evaluation

_Generated 2026-12-03 by `study/score.py`. Every number below comes from the
run described in Methods. "Flagged" means the automated checks raised a possible error; no person has confirmed it._

## Summary

We sampled 100 recruiting interventional trials from ClinicalTrials.gov (prostate 25, bladder 25, kidney 25, testis 25). For each, we compared
the registry's brief summary (A), a one-step plain-language rewrite by a large language model (B), and a verified
workflow (C) in which the same model wrote from a key-facts sheet, code checked the draft against the registry
record, the model revised once, and summaries that still failed were held for human review.

Median Flesch-Kincaid grade level was 17.8 for registry summaries, 8.5 for
one-step rewrites and 7.4 for verified summaries. The automated checks flagged a possible
factual error in 2% of one-step rewrites (2 of 100); nothing checks a one-step
rewrite before release, so these would reach readers. In the verified workflow, 3% of summaries were held for review, and
2% (2 of 100) were released with a flag.

## Background

In BRIDGE-AI 8 (Cano et al., Current Oncology 2025;32(12):696), a generative AI tool rewrote the ClinicalTrials.gov
summaries of 20 recruiting prostate, bladder, kidney and testicular cancer trials. Mean Flesch-Kincaid grade level
fell from 18.2 for the registry text to 7.0. The authors did not assess the accuracy of the content and stated that
human oversight is mandatory. This pilot asks whether automated checks against the structured registry record can
catch factual errors in AI-written lay summaries, and whether a check-and-revise workflow reduces the errors that
reach readers without losing readability.

## Methods

Reported following the CHART statement, the reporting guideline for chatbot health advice studies (BMC Medicine
2025; doi:10.1186/s12916-025-04274-w).

**Data.** The ClinicalTrials.gov API v2 (https://clinicaltrials.gov/api/v2/studies) was queried on
2026-12-02T01:00:03+00:00 for
recruiting trials of each cancer (prostate cancer, bladder cancer, kidney cancer, testicular cancer).
Every record returned for each query was screened. Eligible trials were overall status RECRUITING, study type INTERVENTIONAL, brief summary and detailed description both present; a trial found under more than one cancer is kept only under the first. A random sample per cancer was drawn with
seed 2026. Full records were saved at sampling time (`study/data/trials.jsonl`) so the
analysis does not change if the registry does.

**Model.** qwen2.5:7b, accessed through an OpenAI-compatible API at localhost:11434 with temperature 0. All other settings, including any built-in thinking, were the provider's defaults.
Queries ran from 2026-12-02T01:00:55+00:00 to 2026-12-02T06:22:30+00:00 (UTC). Each summary was written
in a fresh conversation with no memory of other trials. Prompt version 2026-12-01; the prompts are reproduced verbatim in Appendix A.

**Methods compared.** (A) the registry's brief summary, unchanged. (B) one-step rewrite: the model received the
registry record and the instruction in Appendix A and returned a summary. (C) verified workflow: the model also
received a key-facts sheet built from the structured registry fields and returned the summary through a structured
tool call. Code then checked it (below). If any check failed, the model received the list of problems and revised
once. A revision was kept only if it introduced no factual errors. A summary that still had a factual error was
marked for human review. For C, both the first draft and the final summary were scored.

**Outcomes.** Readability: Flesch Reading Ease (FRES), Flesch-Kincaid Grade Level (FKGL), Gunning Fog, SMOG,
Coleman-Liau and Automated Readability Index, computed in `app/readability.py` from the published formulas.
Absolute values differ somewhat between tools, so methods are compared only with each other. Factual errors,
detected automatically by comparing the summary with the registry record: numbers not present in the record, a
phase the trial is not in, a recruitment status that contradicts the record, a sex the trial excludes, drug or
product codes not present in the record, and an empty summary. Every summary was scored with automated checks version 2. While running, the verified workflow made its revise-or-hold decisions with version 1, which raised false alarms that version 2 removes, so some summaries were held for review unnecessarily. The registry's brief summary is part of the record, so for method A a
detected error means its free text contradicts the record's own structured fields. Coverage: whether the summary
mentions the condition, treatment, phase,
recruitment status, eligibility and location (0 to 6). Targets: FKGL of 8 or lower and
120 to 350 words. Cost and speed: tokens and seconds per summary.

**Manual review.** To estimate how well the automated checks agree with a person, one-step and verified summaries
for 20 randomly chosen trials were shuffled into a single sheet with the method hidden. The reviewer
compared each summary with its registry record and recorded whether it contained a factual error and how severe it
was. The key linking items to methods was kept in a separate file until rating was complete.

**Statistics.** Medians with interquartile ranges; proportions with Wilson 95% confidence intervals; paired
Wilcoxon signed-rank tests for FKGL; exact McNemar tests for the presence of a detected error. Reproducibility was
assessed by running B and C twice on a subset of trials. This is an exploratory pilot, so p-values are not adjusted
for multiple comparisons.

## Results

**Table 1. Outcomes by method** (first run of each trial)

| Method | n | FKGL, median [IQR] | FRES, median [IQR] | Words, median [IQR] | Flagged by the checks (95% CI) | Topics covered (of 6), mean | Sent to human review | Tokens per summary, mean | Seconds per summary, median |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A. Registry brief summary | 100 | 17.8 [16.0 to 21.6] | 15.7 [1.1 to 25.8] | 93.0 [45.0 to 168.2] | 0% (0 to 4) | 2.9 | n/a | n/a | n/a |
| B. One-step AI rewrite | 100 | 8.5 [7.3 to 10.7] | 61.9 [52.9 to 66.6] | 145.5 [131.8 to 160.8] | 2% (1 to 7) | 5.1 | n/a | 1531 | 65.2 |
| C. Verified workflow, first draft | 100 | 7.8 [7.0 to 8.9] | 65.0 [56.2 to 69.2] | 146.0 [121.5 to 159.2] | 2% (1 to 7) | 5.3 | n/a | n/a | n/a |
| C. Verified workflow, final | 100 | 7.4 [6.5 to 8.1] | 65.7 [62.3 to 70.0] | 116.0 [98.8 to 141.2] | 4% (2 to 10) | 5.5 | 3% (1 to 8) | 3470 | 103.4 |

**Summaries that would reach readers with a flagged error:** one-step rewrite 2 of 100
(2%); verified workflow 2 of 100 (2%), with 3
held for human review.

**Table 2. Flagged errors by type** (counts)

| Method | unsupported number | wrong phase | wrong status | wrong sex | unknown name | empty summary |
| --- | --- | --- | --- | --- | --- | --- |
| A. Registry brief summary | 0 | 0 | 0 | 0 | 0 | 0 |
| B. One-step AI rewrite | 2 | 0 | 0 | 0 | 0 | 0 |
| C. Verified workflow, first draft | 2 | 0 | 0 | 0 | 0 | 0 |
| C. Verified workflow, final | 2 | 0 | 0 | 0 | 0 | 2 |

**Table 3. Reading level and errors by cancer**

| Cancer | Trials | Registry FKGL, median | One-step FKGL, median | Verified FKGL, median | One-step: any error | Verified: any error |
| --- | --- | --- | --- | --- | --- | --- |
| bladder | 25 | 17.5 | 9.8 | 7.5 | 1 of 25 | 2 of 25 |
| kidney | 25 | 17.1 | 8.5 | 7.1 | 0 of 25 | 0 of 25 |
| prostate | 25 | 17.4 | 8.5 | 7.3 | 0 of 25 | 2 of 25 |
| testis | 25 | 19.7 | 8.0 | 7.6 | 1 of 25 | 0 of 25 |

**Table 4. Paired comparisons**

| Outcome | Comparison | Pairs | Median difference | Test | p |
| --- | --- | --- | --- | --- | --- |
| FKGL | B. One-step AI rewrite vs A. Registry brief summary | 100 | -8.8 | Wilcoxon signed-rank | 2.4e-16 |
| FKGL | C. Verified workflow, final vs A. Registry brief summary | 98 | -10.5 | Wilcoxon signed-rank | 8.59e-18 |
| FKGL | C. Verified workflow, final vs B. One-step AI rewrite | 98 | -1.0 | Wilcoxon signed-rank | 3.27e-08 |
| FKGL | C. Verified workflow, final vs C. Verified workflow, first draft | 98 | 0.0 | Wilcoxon signed-rank | 0.000188 |
| Flagged by the checks | C. Verified workflow, final vs B. One-step AI rewrite | 100 | error only in One-step: 1; only in Verified: 3 | Exact McNemar | 0.625 |
| Flagged by the checks | C. Verified workflow, final vs C. Verified workflow, first draft | 100 | error only in Verified (first draft): 0; only in Verified: 2 | Exact McNemar | 0.5 |

**Table 5. Reproducibility** (the same trials summarized twice)

| Method | Trials run twice | FKGL difference between runs, mean absolute | Same error flag in both runs |
| --- | --- | --- | --- |
| B. One-step AI rewrite | 20 | 2.49 | 100% |
| C. Verified workflow, final | 18 | 0.73 | 85% |

![fkgl_by_method.png](fkgl_by_method.png)
![errors_by_method.png](errors_by_method.png)

<!-- manual-review -->
**Manual review.** Not yet completed. Fill in `manual_review_sheet.csv`, then run `python -m study.manual_review`.
<!-- manual-review -->

## Next steps

- Compare the automated checks with human reviewers. The blinded sheet and the records to rate it against are in this
  folder (`manual_review_sheet.csv`, `manual_review_records.md`); after rating, run `python -m study.manual_review`.
- The checks look for wrong numbers, phases, recruitment status, sex and drug codes. Errors of meaning, such as an
  overstated benefit, need a person or a different kind of check.
- Other models can be added by giving each run its own outputs file and results folder.

## Limitations

- The automated checks are heuristics. They catch wrong numbers, phases, statuses, sex restrictions and product codes,
  but not wrong meaning expressed in words (for example an overstated benefit). Until people review a sample, how
  much they miss is unknown, and a flag is a possible error, not a confirmed one.
- The manual review, once done, has one reviewer who also built the system; shuffling hides the method but may not
  fully blind it.
- This report covers one model and one prompt version; results may differ for other models.
- Readability formulas measure sentence and word length, not understanding. No patients were involved.
- Registry records can be incomplete or internally inconsistent; checks treat the structured fields as ground truth.

## Appendix A. Prompts (verbatim)

One-step rewrite (B):

```
You write plain-language summaries of clinical trials for patients and families.
Rewrite the trial record below so that a reader at an 8th-grade reading level can understand it.
Cover what the study is testing and why, who can join, what taking part involves, the study phase and
recruitment status, and where it takes place. Use only information in the record. Write 150 to 300
words in short sentences. Return only the summary.
```

Verified workflow (C):

```
You write plain-language summaries of clinical trials for patients and families.
Rewrite the trial record below so that a reader at an 8th-grade reading level can understand it.
Cover what the study is testing and why, who can join, what taking part involves, the study phase and
recruitment status, and where it takes place. Use only information in the record. Write 150 to 300
words in short sentences. Use the exact values from the key facts for phase, recruitment status, number of participants, ages, sex and treatment names. Do not add numbers, names or claims that are not in the record. Call submit_summary with the summary.
```

The verified workflow's user message contains the key-facts sheet followed by the same registry record given to B.
Revision feedback is sent as a tool result listing each problem found by the checks.

## Appendix B. Files

`study/data/manifest.json` (query and sample), `study/data/trials.jsonl` (registry records),
`study/data/outputs.jsonl` (every summary with model, timestamps, tokens and latency), `study/results/scores.csv`
(every check for every summary).
