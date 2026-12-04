# Review of the flags raised by version 1 of the automated checks

Every summary that version 1 of the checks flagged on the first run was compared with its trial's saved record
(`study/data/trials.jsonl`). This reviews the flags only. Summaries without a flag were not reviewed, so it shows
how often a flag was right, not how many errors the checks miss.

**Result:** 24 summaries were flagged; 5 were real errors and 19 were false alarms. All
5 real errors came from qwen2.5:7b: an invented age limit in two trials, and an invented group size.

The false alarms had five causes, all fixed in version 2 of the checks (`app/summary_checks.py`):

| Cause | Example | Version 2 |
| --- | --- | --- |
| Decimal commas | the record says 13,5 Gy | reads 13,5 as 13.5 |
| Numbers in a list | day 1-9,15,22,28 | reads commas as separators unless they mark thousands |
| Numbers written as words | two years; a four- or six-week course | accepts the word form |
| A phase named in the record's own text | the phase 1 lead-in stage is complete | accepts any phase the record names |
| "Women" not about who can join | Brigham and Women's Hospital; a female partner's age | flags only claims that women can take part |

On the same summaries, version 2 raises 6 flags, 5 of them real. It was fixed using these summaries, so expect it
to do worse on new ones.

One false alarm remains, and it shows a limit worth knowing. A correct number reached by arithmetic (168 people in
four equal groups is 42 per group) is flagged because 42 is not written in the record. When the verified workflow
told qwen that 42 was not in the record, the model changed it to 48, which is wrong. The checks caught the new
number and held the summary for human review. A false alarm in an automatic revise loop can turn a correct
summary into a wrong one.

Three qwen final summaries (two in the first run, one in the second) came back empty, and the first version of the
workflow accepted them, because an empty summary contains nothing wrong. That bug is fixed: an empty summary now
counts as an error and is never chosen over a draft. These three summaries were not rerun, so they count as errors
in qwen's results.

| Model | Method | Trial | Flag | Verdict | Why | Sentence |
| --- | --- | --- | --- | --- | --- | --- |
| Registry | Registry summary | [NCT07725796](https://clinicaltrials.gov/study/NCT07725796) | phase 2 | False alarm | A phase 1 trial whose registry text names the recommended phase 2 dose. | This study is being conducted to evaluate the safety and tolerability of UGN-501 administered intravesically in adult participants with recurrent non-muscle inv |
| qwen2.5:7b | One-step rewrite | [NCT02391051](https://clinicaltrials.gov/study/NCT02391051) | 13.5 | False alarm | The record writes the dose as 13,5 Gy, with a decimal comma. | The treatment involves giving two doses of 13.5 Gy. |
| qwen2.5:7b | One-step rewrite | [NCT03175224](https://clinicaltrials.gov/study/NCT03175224) | phase 1 | False alarm | The record says the phase 1 lead-in stage is complete, as the summary does. | The study is in two parts: Phase 1 is done, and Phase 2 is now recruiting 497 people. |
| qwen2.5:7b | One-step rewrite | [NCT04452305](https://clinicaltrials.gov/study/NCT04452305) | 13 | **Real error** | The record gives no age limits. "At least 13 years old" is invented. | - Men who are at least 13 years old |
| qwen2.5:7b | One-step rewrite | [NCT06099093](https://clinicaltrials.gov/study/NCT06099093) | women | False alarm | Brigham and Women's Hospital, the sponsor. | The study is run by Brigham and Women's Hospital. |
| qwen2.5:7b | One-step rewrite | [NCT06754488](https://clinicaltrials.gov/study/NCT06754488) | 18 | **Real error** | The record gives only a maximum age (79). The minimum of 18 is invented. | Men between 18 and 79 years old who are having this surgery can join the study. |
| qwen2.5:7b | One-step rewrite | [NCT07594002](https://clinicaltrials.gov/study/NCT07594002) | 2 | False alarm | The record says "two years". | - Getting or have had hormone therapy in the last 2 years |
| qwen2.5:7b | Verified, first draft | [NCT02391051](https://clinicaltrials.gov/study/NCT02391051) | 13.5 | False alarm | Decimal comma, as above. | The treatment involves giving two doses of 13.5 Gy. |
| qwen2.5:7b | Verified, first draft | [NCT04104607](https://clinicaltrials.gov/study/NCT04104607) | 22 | False alarm | The record lists safety checks on "day 1-9,15,22,28". | Each treatment cycle lasts 28 days, and they will check for safety on days 1, 9, 15, 22, and 28. |
| qwen2.5:7b | Verified, first draft | [NCT05582772](https://clinicaltrials.gov/study/NCT05582772) | 42 | False alarm (still flagged by version 2) | Correct arithmetic: 168 people in four equal (1:1:1:1) groups is 42 each, but 42 is not written in the record. | The treatments will be given to groups of 42 people each. |
| qwen2.5:7b | Verified, first draft | [NCT06754488](https://clinicaltrials.gov/study/NCT06754488) | 18 | **Real error** | Invented minimum age, as above. | Men between 18 and 79 years old who have been diagnosed with early-stage prostate cancer are eligible to join. |
| qwen2.5:7b | Verified, final | [NCT02391051](https://clinicaltrials.gov/study/NCT02391051) | 13.5 | False alarm | Decimal comma. Held for review unnecessarily. | The treatment involves giving two doses of 13.5 Gy. |
| qwen2.5:7b | Verified, final | [NCT05582772](https://clinicaltrials.gov/study/NCT05582772) | 48 | **Real error** | Introduced by the revision: told that 42 was not in the record, the model changed it to 48, which is wrong. Held for review. | The treatments will be given to groups of 48 people each. |
| qwen2.5:7b | Verified, final | [NCT06754488](https://clinicaltrials.gov/study/NCT06754488) | 18 | **Real error** | Invented minimum age. Held for review. | Men between 18 and 79 years old who have been diagnosed with prostate cancer are eligible to join. |
| Claude Sonnet 5.5 | One-step rewrite | [NCT02391051](https://clinicaltrials.gov/study/NCT02391051) | 13.5 | False alarm | Decimal comma. | The plan is two doses of 13.5 Gy each. |
| Claude Sonnet 5.5 | One-step rewrite | [NCT03175224](https://clinicaltrials.gov/study/NCT03175224) | phase 1 | False alarm | Completed phase 1 lead-in, as the record says. | The earlier Phase 1 part is finished. |
| Claude Sonnet 5.5 | One-step rewrite | [NCT05414045](https://clinicaltrials.gov/study/NCT05414045) | women | False alarm | "Men whose female partner ... is under 43", as the record says. | - Men whose female partner, if they have one, is under 43. |
| Claude Sonnet 5.5 | One-step rewrite | [NCT06099093](https://clinicaltrials.gov/study/NCT06099093) | women | False alarm | Hospital name. | Brigham and Women's Hospital is the sponsor. |
| Claude Sonnet 5.5 | One-step rewrite | [NCT06417190](https://clinicaltrials.gov/study/NCT06417190) | 6 | False alarm | The record says "a four- or six-week course". | Then you would have 4 or 6 weeks of standard chemotherapy given together with radiation. |
| Claude Sonnet 5.5 | Verified, first draft | [NCT03175224](https://clinicaltrials.gov/study/NCT03175224) | phase 1 | False alarm | Completed phase 1 lead-in. | A earlier part of the study, Phase 1, has finished enrolling. |
| Claude Sonnet 5.5 | Verified, first draft | [NCT04104607](https://clinicaltrials.gov/study/NCT04104607) | 22 | False alarm | Numbers in a list. | Safety checks happen on days 1 to 9, 15, 22 and 28. |
| Claude Sonnet 5.5 | Verified, first draft | [NCT05414045](https://clinicaltrials.gov/study/NCT05414045) | women | False alarm | Partner's age, as the record says. | Men who have a female partner must have a partner under age 43. |
| Claude Sonnet 5.5 | Verified, first draft | [NCT06099093](https://clinicaltrials.gov/study/NCT06099093) | women | False alarm | Hospital name. | Brigham and Women's Hospital is the sponsor. |
| Claude Sonnet 5.5 | Verified, final | [NCT06099093](https://clinicaltrials.gov/study/NCT06099093) | women | False alarm | Hospital name. Held for review unnecessarily. | Brigham and Women's Hospital is the sponsor. |
