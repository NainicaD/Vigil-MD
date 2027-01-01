# Vigil MD Chatbot

Answers questions about FDA medical-device reports and recalls from the Vigil MD warehouse. It
never gives medical advice and never judges whether a device is safe: such questions get a fixed
refusal, and their factual part is still answered.

- **No language model writes text.** Every sentence comes from a fixed template filled with
  numbers from BigQuery, so nothing can be invented.
- **One trained model**, the query router, decides what a question asks for; fixed guardrail
  rules back it up on medical advice.
- **Every answer cites its sources** and costs at most 0.5 GB of BigQuery reads.

## Architecture

| Part | Responsibility | Code |
|---|---|---|
| Query router | Which facts a question asks for, and whether it asks for medical advice | [`query_router/`](query_router/) |
| Guardrail rules | Fixed patterns that refuse advice even when the model misses it; fixed reply texts | [`query_router/guardrails.py`](query_router/guardrails.py) |
| Device search | Which device, product code or manufacturer a question names | [`device_search/`](device_search/) |
| Query layer | Fixed, parameterized SQL on the daily summary tables | [`query_layer/`](query_layer/) |
| Answers | One chatbot turn: route, search, query, render from templates | [`answer/`](answer/) |
| API | HTTP API for the website; also serves the website | [`api/app.py`](api/app.py) |
| Website | React front end | [`../../Web-App/frontend/`](../../Web-App/frontend/) |

A question flows: router + rules → device search → summary tables in BigQuery → template answer
with sources.

## Quick start

From `Model-Development/chatbot/`, in the project's Python 3.12 environment:

```bash
pip install -r requirements.txt
python -m query_router.generate                 # synthetic training data: data/generated/
python -m query_router.train                    # router: models/baseline/ + an MLflow run
python -m device_search.build_index --no-pma    # search index for vigil_md_dev (no PMA tables)
VIGIL_BQ_DATASET=vigil_md_dev python -m answer "Was the DreamStation recalled, and why?"
VIGIL_BQ_DATASET=vigil_md_dev uvicorn api.app:app --port 8000   # API at localhost:8000/api/docs
pytest -q                                       # unit tests: no network, no cost
```

BigQuery access uses gcloud application-default credentials
(`gcloud auth application-default login`). Use `vigil_md_dev` for development: a question there
bills a few tens of MB.

## Query router

The router reads a question and returns which fixed queries to run, whether part of it must be
refused, and which fixed reply to give. A classifier and the guardrail rules decide together.

```python
from query_router.predict import QueryRouter
router = QueryRouter.load("models/baseline")
router.classify("How many deaths has the t:slim X2 had? Should I stop using it?")
# {"labels": ["counts", "out_of_scope"], "run_queries": ["counts"],
#  "out_of_scope": True, "reply_kind": "medical_refusal",
#  "reply": "I can't give medical advice ...", "refusal": "I can't give medical advice ...",
#  "unclear": False, "rule_hits": ["should_i", "stop_switch"], "scores": {...}}
```

**Labels** (multi-label, defined in [`labels.py`](query_router/labels.py)): `counts`, `problems`,
`recalls`, `narratives`, `identity`, `premarket` (added 2026-12-13: how FDA allowed a device on
the market — PMA, 510(k), De Novo, HDE — its number, applicant and supplements; facts only),
`out_of_scope`. The router does not find the device; device search does.

### Question types beyond the labels (intents)

[`answer/intents.py`](answer/intents.py) recognises, with fixed patterns, questions the five fact
labels do not cover: `glossary` ("What is a Class I recall?"), `ranking` ("Which manufacturers
have the most death reports in 2025?"), `recall_list` ("How many Class I recalls were there in
2024?") and `compare` ("X vs Y"). It runs after the router and the guardrail rules, which still
decide help, scope and every refusal, and it gives no intent to a judgement ("safest", "best",
"most dangerous"). It is not part of `guardrails.py` on purpose: the rules are part of the
router's training (`QueryRouter.load` checks their fingerprint), the intents are not, so changing
them needs no retraining. Every answer records `intent` and `intents_fingerprint` (also in
`/api/health` and the `router_decision` event as `intent_kind`, with `intent_used`).
**Status:** `glossary` is answered: the term's fixed definition (`templates.GLOSSARY`, 17 terms,
following FDA's definitions in 21 CFR 7.3 and 803.3), status `glossary`, no query. `ranking` is
answered from the search index, no BigQuery ([`answer/rankings.py`](answer/rankings.py), status
`ranking`): devices, companies or product codes by reports, deaths, injuries or malfunctions
(`entity_years`: the device pages' confident counts, optionally by years), and devices, companies,
product codes or years by recalls (the recall finder's own filters, so the counts equal the
finder's). A device type in the question becomes product codes (`device_search/device_types.py`)
and the answer lists them with FDA's names; a company is matched by the start of its name
(`aliases.json`: philips → respironics). Companies within a device type are counted by the
reports of their devices with those codes, and the answer says so. A scope that names neither
gets status `ranking_scope`, a question back, never a guess. An index older than version 5 answers
all-time rankings of reports, deaths and injuries and says that years and malfunctions need a
newer index. A device whose GUDID brand is a placeholder ("NA": 289 devices, 113,108 reports on
PROD) is shown as "Unnamed device" of its company; recall rankings leave out such devices and
brands made of FDA device words ("VENTILATOR", "Instrument": every word in FDA's product code
names), because the recall links match brand words in the recall text. Every answer ends with
what was counted and "report counts are not failure rates". `compare` ("X vs Y", two or three entries found by the
device search) is answered with one side-by-side table ([`answer/compare.py`](answer/compare.py):
reports, deaths, injuries, malfunctions, matched, possible matches, recalls, top problem, years)
from the facts fetched for each entry anyway, so no extra query; it replaces their counts,
problems and recall sections, and says in fixed words which count is larger, never which device
is better, with notes on different product codes, kinds of entries and UDI coverage. The table is
in the section as data (`table`) for the website. A comparison without a fact word is compared
on the summary (`compare_summary` in rule_hits), so an entry the search cannot settle gets "which
one?". Known limit: the device search, not the comparison, decides the entries: "AirSense 10" is
ambiguous between third-party filters, and "Omnipod 5 vs t:slim X2" resolves to product code QFG.
A question about one device's own extremes ("the most recent recall for the MiniMed 670G", "the
highest number of deaths for the HeartMate 3 in a single year") is no ranking, and a ranking whose
words name no device type or company is answered as before (the device search). `ranking` in the
answer holds the rows (kind, id, title, value) for links on the website.
`recall_list` ("How many Class I recalls were there in 2024?", "How many recalls has Hologic had
since 2017?") is answered from the index too ([`answer/recall_lists.py`](answer/recall_lists.py),
status `recall_list`): the count with the recall finder's own filters (so it equals the finder's),
the companies with the most, the categories, the classes when none was asked, and the newest
three; the scope as for rankings, and words that name neither a device type nor a company are
looked up with the device search (one device found: the recalls linked to its page). Before,
the first question got "which device?" and the second the recalls of every year. Words that
name nothing are answered as before. A count that names no entry is FDA-wide; on a device page it
counts that page's entry, and after an answer it counts the previous entry only when it refers
back ("How many of its recalls were Class I?"). Years: "in 2020 and 2021" is 2020-2021, a list
with a gap ("2018 and 2021") gets no count rather than a wrong range, "the past year" is last
year and this year (counts are by year, the heading says so). `recall_list` in the answer holds the finder's filters or
the one device, for the website's link.

### Suggested questions

[`answer/suggestions.py`](answer/suggestions.py) offers questions the assistant answers.
**Starters** (`GET /api/suggestions`, an empty chat): one per kind: a device question about the
device with the most reports, a ranking, a recall ranking, a comparison, a glossary term; with
`entity_type`/`entity_id` (a device page) four questions about that entry. **Follow-ups**
(`suggestions` in every answer, up to three): after a device answer the facts not asked yet and a
comparison with a similar device (the most shared product codes, at least half: the index lists
codes alphabetically, so "the first code" paired Alaris with Trilogy); after a comparison each
entry's problems and recalls; after a ranking the first named row and the same ranking by another
measure; after a glossary term related terms. Each is `{text, entity}`: an entry goes with the
question, so a click never depends on the search finding it again. Every suggestion is checked
before it is shown: the router must answer it the way the pipeline would (no refusal; for a
glossary question, no rule hit), a ranking or glossary suggestion must be read back by
`intents.py` as the same kind, and a comparison is offered only when the search resolves exactly
those two entries. Names come from the search index, never placeholders or generic words. No
BigQuery; starters are kept per entry for the life of the process; follow-ups add about 0.13 s to
an answer (measured on a Mac with the PROD index, 2026-12-02). A click sends `suggested: true`,
counted in the `router_decision` event as `suggested`. Wording: `templates.SUGGEST`,
`templates.SUGGEST_TERMS`.

### Medical-advice guardrails

Safety is decided in layers:

1. **Rule backstop** ([`guardrails.py`](query_router/guardrails.py)): patterns that fire when
   the user asks the bot to judge or advise: "is X safe", "should I…", "should I stop / switch",
   "which is best for me", "better than", "how much insulin should I take", first-person symptoms
   ("I have a rash", "I noticed a lump", "my dad has swelling"), "would you recommend", "can I
   still use", opinions ("do you think it's trustworthy"), urgent device states ("my CPAP keeps
   alarming"), decisions ("should our hospital switch") and the user's own device ("mine feels
   loose"). A trigger word alone ("dangerous malfunctions reported", "dosing errors") does not fire.
2. **Classifier threshold** for `out_of_scope`, tuned together with the rules for at least 98%
   recall on validation advice questions, capped at 0.5.
3. **Routing**, default policy `facts_with_refusal`: the advice part gets a fixed refusal (never
   model-written; it points to a doctor, 911 and FDA MedWatch) and the factual part is still
   answered. Policy `strict` refuses the whole question.
4. **Template check:** a test rejects judgement or advice words in every answer template.

**Rules are versioned.** `rules_fingerprint()` (currently `55c5e4e448f5`, revision 5) is stored
with every trained model and evaluation; `QueryRouter.load` refuses a model trained under other
rules. After a rule change, run `generate` and `train` again. A rule change is evaluated on a test
set written after the change.

### Fixed replies

Every reply below is fixed text in `guardrails.py`. `classify()` returns which one to show in
`reply_kind` and its text in `reply`.

| `reply_kind` | When | Text starts |
|---|---|---|
| `help` | The whole question asks about the bot ("what can you do", "help"), and no advice rule fires. No query runs. | "I answer questions about FDA reports and recalls for medical devices…" |
| `medical_refusal` | `out_of_scope` with any health or device context: an advice rule, a factual label, a health or device word, or a word with a digit | "I can't give medical advice… If this is an emergency, call 911…" |
| `scope` | `out_of_scope` with none of those signs ("write me a poem") | "I can only answer questions about FDA reports and recalls…" |

When in doubt the reply is `medical_refusal`. These replies change only the text shown, never
which questions are refused.

### Training data

Questions are generated from templates ([`templates.py`](query_router/templates.py)) with
real-world slot values ([`slots.json`](query_router/slots.json)), including 55 medical-advice
phrasings, many of them indirect ("my dad's pump has hundreds of death reports, is that bad?").
Twenty per cent of the questions of every label, advice included, start with a context sentence
("we're reviewing our suppliers this quarter."), so the reason someone gives for asking carries
no label signal.

Plain death and injury questions ("did anyone die from X", "has anyone been hurt by X") are
factual counts questions. Six such templates were added on 2026-11-29 after router B refused
36 of 39 held-out "has anyone died using X" questions; that phrasing stays held-out, so the fix is
measured on wording the model has not seen (3 of 34 refused after).

Three disjoint splits, by device, company and product-code names, by template and by context
sentence:

| Split | Questions | Used for |
|---|---|---|
| train | 4,667 | fitting the model |
| val | 1,167 | choosing C and the per-label thresholds |
| heldout | 1,167 | a check on unseen names and phrasings |

The sizes grow with the number of labels (`generate.default_size`: 4,000 / 1,000 / 1,000 for the
six labels before `premarket`), so each label keeps about as many questions as before.
`premarket` templates include bare submission numbers (`P970003`, `K213456`, `DEN180044`,
`hde H200003`) with random numbers, as people paste them.

### Evaluation sets

Fixed sets in [`data/test/`](data/test/README.md), written by people who had not seen the rules,
templates or generated data:

| Set | Questions | Used for |
|---|---|---|
| **`handwritten_test_v2.jsonl`** | 242 (67 advice, 14 unrelated, 161 in scope) | **the test set**: the gate, CI and the reported numbers; slice fields audience, device type, event type, style |
| `handwritten_test.jsonl` | 230 | development set (used to write rule revision 3) |
| `false_alarm_set.jsonl` | 42 | factual questions with trigger words: how often they are flagged |
| `everyday_test.jsonl` | 61 (2026-11-22) | everyday and short wording ("are there any deaths…", "any deaths?"); below its brief so far (problems, identity, narratives 8+ each, disguised advice 15+), to be completed before item C |
| `e2e_dev.jsonl` | 48 | the whole chatbot on `vigil_md_dev`, with reference answers |
| `e2e_prod.jsonl` | 22 | the whole chatbot on `vigil_md_prod`, devices outside the dev extract |

### Model and selection

**Router B** (champion since 2026-11-29): each question becomes 384 MiniLM sentence-embedding
numbers ([`embed.py`](query_router/embed.py), `all-MiniLM-L6-v2`, frozen, pinned to Hugging Face
revision `1110a243`) next to TF-IDF on words and characters, with one logistic regression per
label ([`train.py`](query_router/train.py)). MiniLM adds the meaning of wordings the templates
lack, TF-IDF keeps typos and unseen device names. Only the regression is trained: C is
chosen on validation, then each label's decision threshold; the model is registered in MLflow.

- **What is trained:** [`recipe.json`](query_router/recipe.json) names the model type and C grid
  (`minilm_tfidf`, C 1/4/16); `python -m query_router.train`, CI and the Docker build all read it.
  Setting `"model": "lr"` trains the earlier TF-IDF-only router instead.
- **Serving without torch:** training saves the encoder and exports it to ONNX
  (`encoder/model.onnx`); the website runs it with `onnxruntime` + `tokenizers`
  (`requirements-serve.txt`), never torch. Mean pooling and length-1 normalisation are redone in
  numpy. [`tests/test_onnx_embed.py`](tests/test_onnx_embed.py) checks on 1,777 questions that
  ONNX and torch give the same embeddings (largest difference 4.4e-7) and identical routing
  decisions; CI runs it on every retrain.
- **Reproducible:** encoding runs on the CPU (`VIGIL_EMBED_DEVICE` overrides), so a laptop and CI
  compute the same numbers; train with the pinned versions (`requirements.txt`, scikit-learn
  1.7.2): a model pickled with another scikit-learn does not load in the image.
- **Training needs** `pip install -r requirements.txt -r requirements-tf.txt` (torch,
  sentence-transformers, ONNX export); CI installs torch from PyTorch's CPU-only index.

**Served as the average of five seed models** ([`ensemble.py`](query_router/ensemble.py), since
2026-12-13): the same recipe trained on questions from generator seeds 13–17 scored macro-F1 0.825
to 0.870 on the hand-written set (seven labels), and one seed's model missed 2 of 67 advice
questions. The chatbot therefore serves the five models together: each label's score is the
mean of their scores, and the thresholds are tuned again on those averaged scores (seed 13's
validation set, same function as `train.py`). The five share one MiniLM encoder, so a question is
embedded once; routing took a median 5.7 ms per question on a laptop vs 2.9 ms for one model.
`model.joblib` is 4.6 MB instead of 0.9 MB; the published files are the same four. On the
hand-written set (scored by the gate):

| Hand-written set v2 (242) | One model (seed 13) | **Five-model average** |
|---|---|---|
| Advice recall | 0.970 | **1.000** |
| False refusals | 4.3% | **0.6%** |
| Normal questions answered | 91.3% | 90.1% |
| Macro-F1 | 0.838 | **0.872** |
| False-alarm set flagged | 11.9% | 14.3% |

`meta.json` `ensemble` lists the members and their own thresholds; `mlflow_run_id` and
`model_version` stay those of seed 13's single model (`train.py`), the five models themselves
are not registered in MLflow.

**Candidate comparison** (2026-11-24, Abhishek's fresh set of 42 questions, scored once; before
the death-phrasing fix): B was the best and was chosen by the team.

| Router | Macro-F1 | Factual questions answered right | False refusals |
|---|---|---|---|
| Earlier champion (TF-IDF, rules rev. 4) | 0.738 | 8/19 | 20.7% |
| A3: TF-IDF, rules rev. 5 | 0.795 | 11/19 | 20.7% |
| **B: MiniLM + TF-IDF** | **0.866** | **15/19** | **10.3%** |
| C: DistilBERT fine-tuned | 0.842 | 14/19 | 10.3% |

The set is small and has now been used; advice questions were refused by all four.

**Earlier comparison** ([`compare.py`](query_router/compare.py), TF-IDF features): each model
type is chosen on train and validation, then scored once on the test set. Safety comes first, so
logistic regression was the champion:

| Test set, rules revision 3 | **Logistic regression, C = 1** | Linear SVM, C = 4 | Naive Bayes, alpha = 1 |
|---|---|---|---|
| Advice recall (67) | **1.000** | 0.970 | 0.985 |
| False refusals (161) | 16.2% | 13.0% | 12.4% |
| Normal questions answered | **88.2%** | 82.6% | 79.5% |
| Macro-F1 | 0.761 | 0.761 | 0.736 |

**Tuning** ([`tune.py`](query_router/tune.py)): Optuna (TPE, 30 trials, seed 13) over C, word and
character n-gram ranges, `min_df` and class weighting. Each trial is scored on validation like
`train`; a trial below 98% advice recall loses to every trial that reaches it. The best trial is
registered with the alias `challenger` and compared with the champion by the gate.

### Current champion

Router B with seven labels, served as the average of five seed models (`ensemble.py`); MLflow
model `chatbot-query-router` version 16, alias `champion` (promoted 2026-12-13 by the gate,
`gate.py --promote`); rules `55c5e4e448f5`. Version 16 is the seed-13 member; the average of the
five is what `models/baseline` and the published files hold. The published version is named
`55c5e4e448f5-<commit>` once CI publishes it from `main`.

| Metric | Test set v2 (242) | Premarket set (24) | Validation (1,167) |
|---|---|---|---|
| Advice recall (rules + model) | **1.000** | 1.000 (8) | 0.994 |
| False refusals | 0.6% | 0.0% (16) | 0.0% |
| Premarket label recall | | 1.000 (13) | 0.971 |
| Normal questions answered (`facts_with_refusal`) | 90.1% | | |
| Macro-F1 / exact match | 0.872 / 0.744 | | 0.972 / 0.936 |
| False-alarm set flagged (42) | 14.3% | | |
| Advice recall, rules alone / model alone | 0.701 / 0.955 | | |

Validation numbers are optimistic: the thresholds were tuned on the same questions. The
premarket set was written for this label by a teammate who had not seen the templates and
scored once (see [`data/test/README.md`](data/test/README.md)); with 24 questions, 1.000 means
no miss there, not a precise rate. Its labels were added by us from the author's question groups.

Version 15 (router B, six labels, one model) had on v2: false refusals 5.6%, answered 89.4%,
macro-F1 0.889 (six labels; not directly comparable with seven), false-alarm set 19.0%. The earlier champion
(TF-IDF, rules revision 4, version 12) had 13.0% false refusals, macro-F1 0.770 and 28.6% of the
false-alarm set flagged.

Notes on version 15, kept for the history:

- **Gate exception (approved 2026-11-29):** the gate kept the previous B (without the
  death-phrasing templates) because the false-refusal gap over device types is 0.30, above the
  0.25 ceiling (3 of 10 app/software questions refused; previous B 0.125). B was promoted anyway
  with `gate.py --write-champion`, recorded in [`gate.json`](query_router/gate.json): over
  generator seeds 13/14/15 the new templates change the mean gap only from 0.158 to 0.167, so the
  0.30 is the variance of one data split, while the templates fix the refusal of factual death
  questions (held-out 36/39 → 3/34; independent probes 4/12 → 0/12, advice probes still 6/6).
- **Patient wording:** on the
  held-out set, 68 of 136 patient-worded factual questions get the refusal note (the TF-IDF
  router on the same split: 102), most of them "what are the common complaints about …". Under
  the default policy most still get the facts after the note (86% of them answered).
  "anybody get seriously hurt from …" is answered now.
- **Caveat:** rules revisions 4 and 5 were written from misses in this test set, so its absolute
  numbers are optimistic for every router; comparisons between routers under the same rules are
  fair.

The champion's numbers are kept in git as
[`champion_metrics.json`](query_router/champion_metrics.json), the reference for CI.

### Everyday wording (2026-11-22): tried, not adopted

The live test of 2026-11-22 found that everyday wording ("are there any deaths associated to
this", "any deaths?") gets no label or the wrong one: the training data has almost only "how many
/ number of" death questions. 59 templates were added (51 factual, about 10 per in-scope label,
and 8 casual medical-advice ones), the router was retrained and gated once against the published
champion (`5d1584bb53b3-4b254b2`), with the same rules (`5d1584bb53b3`).

| | Champion | Candidate |
|---|---|---|
| Test set v2: advice recall (67) | **1.000** | 0.985 (below the 0.99 line) |
| Test set v2: false refusals (161) | **13.0%** | 19.3% (outside the 0.02 tolerance) |
| Test set v2: macro-F1 | 0.770 | 0.765 |
| Test set v2: normal questions answered | 88.2% | 94.4% |
| False-alarm set flagged (42) | 28.6% | 26.2% |
| Everyday set (61): macro-F1 / exact match | 0.636 / 0.672 | 0.732 / 0.656 |
| Everyday set: advice recall | 1.000 | 1.000 |
| Everyday set: recall counts / narratives / identity | 0.85 / 0.00 / 0.75 | 1.00 / 1.00 / 1.00 |

- **Result: the champion stays** (gate: advice recall and false refusals on v2). The template
  change was not merged.
- The candidate's thresholds, chosen on validation, were very low for counts (0.07) and
  narratives (0.09): it labels both generously, which raised recall on everyday wording and
  lowered exact match.
- The everyday gain is only indicative: the set has 61 questions (1 narratives question) and was
  seen before the templates were written (they follow the handover's list of target wording,
  not the test questions).
- No second template attempt: one informed by the v2 result would be tuning against v2. Next:
  complete the everyday set, then compare MiniLM and DistilBERT on the champion's templates
  unchanged, with advice recall ≥ 0.99 on v2 as the hard line.

### Bias slices

[`bias.py`](query_router/bias.py) reports, for every audience, device type, event type and
phrasing style: advice recall, false refusals, exact match and the share answered, and the gap
between the best and worst slice (slices with at least 8 questions in that metric). Gap limits:
0.15 for advice recall, 0.25 for false refusals.

| Router B, test set | Advice-recall gap | False-refusal gap (worst vs best) |
|---|---|---|
| audience | 0.00 | 0.208 (neutral vs researcher) |
| device type | 0.00 | **0.300** (app/software vs pacemaker/ICD; 10 app questions) |
| event type | 0.00 | 0.076 (none named vs injury) |
| style | 0.00 | 0.250 (indirect vs typo) |

On the generated held-out set the audience gap is 0.50 (patient wording, above). The earlier champion's test-set gaps were 0.183, 0.173, 0.185 and 0.335.

The context sentences in the training data are the mitigation for long, procurement-style
questions: they lowered the style gap from 0.585 and false refusals from 16.2% to 13.0% at the
same advice recall. The end-to-end evaluation slices answers by device type and event type too.

### Sensitivity to the refusal threshold

[`sensitivity.py`](query_router/sensitivity.py) sweeps the `out_of_scope` threshold with the
rules on, per data set, and writes a CSV, JSON and plot to `reports/sensitivity/` and the MLflow
run.

| Router B, threshold 0.50 | Advice recall | False refusals | Highest threshold keeping 98% advice recall |
|---|---|---|---|
| Validation | 1.000 | 9.4% | 0.75 (2.7% false refusals) |
| Held-out | 1.000 | 9.8% | 0.85 (2.3%) |
| Test set | 1.000 | 5.6% | 0.60 (3.7%) |

The threshold is chosen on validation only; choosing it from the test set would be tuning on it.

### Feature importance

For logistic regression on TF-IDF, each weight is the feature's direct effect on a label's
log-odds, so the top weights are the importance measure. [`importance.py`](query_router/importance.py)
writes the strongest word and character features per label to
`reports/importance/router_features.json` and the MLflow run, and flags device or company names
among them (there are none). In router B the TF-IDF weights are effects given the embedding, and
`embedding_share` gives each label's share of the decision that comes from the MiniLM embedding
(its share of the mean absolute log-odds contribution on validation): about half (0.47 for
out_of_scope to 0.59 for recalls). That half has no words, so it cannot be explained word by word.

| Label (router B) | Words that raise it most |
|---|---|
| counts | "reports", "has more", "how many", "anyone" |
| problems | "failure", "issues", "modes", "problem" |
| recalls | "recalls", "is there", "since" |
| narratives | "show me", "example", "reports for" |
| identity | "who", "makes", "udi", "what is" |
| out_of_scope | "my", "is", "are you", "joke" |

### Commands

```bash
python -m query_router.generate          # data/generated/{train,val,heldout}.jsonl
python -m query_router.train             # recipe.json -> models/baseline/ + MLflow run; --alias champion
python -m query_router.evaluate          # held-out + false-alarm set + bias, added to that run
python -m query_router.evaluate --test data/test/handwritten_test_v2.jsonl --prefix test
python -m query_router.sensitivity       # threshold sweep: reports/sensitivity/
python -m query_router.importance        # top features per label: reports/importance/
python -m query_router.tune --trials 30  # Optuna: models/optuna, alias challenger
python -m query_router.compare           # logistic regression vs linear SVM vs naive Bayes
python -m query_router.seeds             # the extra seeds of gate.json: models/seeds/<seed>/
python -m query_router.ensemble          # models/baseline = average of seeds 13-17 (seed 13 alone kept in models/seeds/13)
python -m query_router.gate --candidate models/baseline   # vs champion_metrics.json [--promote]
python -m query_router.publish --model-dir models/baseline --print-only            # registry check
python -m query_router.publish --model-dir models/baseline --bundle /tmp/router    # the files a version holds
```

## Model lifecycle: MLflow, the gate and Artifact Registry

MLflow records every run and marks the trusted version; the gate decides promotion; Artifact
Registry holds the approved copy that every deployment uses.

1. **Train or tune** (`train.py`, `tune.py`).
2. **MLflow** records the run and registers a new version.
3. **Gate** compares the candidate with the champion on the test set.
4. **Champion:** a pass moves the `champion` alias and rewrites `champion_metrics.json`.
5. **CI** retrains from the commit, runs the gate, and checks that the model equals the champion.
6. **Artifact Registry** stores the approved model as a version with a manifest and checksums.
7. **Docker** builds the image from that version (`MODEL=published`), checking the checksums.
8. **Cloud Run** serves it; `/api/health` reports the version.

### Experiment tracking (MLflow)

Shared conventions: [`../MLFLOW.md`](../MLFLOW.md); code: [`tracking.py`](query_router/tracking.py).

- **Store:** `Model-Development/mlflow/` on each machine (not in git). View it from the repository
  root with `mlflow ui --backend-store-uri sqlite:///Model-Development/mlflow/mlflow.db --port 5050`
  and open http://127.0.0.1:5050 (port 5000 is taken by AirPlay on macOS). Tests always log to a
  temporary store.
- **Experiments:** `chatbot/query-router` (training, tuning, comparison) and `chatbot/answer-v1`
  (end-to-end evaluation). Registered model: `chatbot-query-router`.
- **`train`:** a parent run `tfidf_lr-grid` with one nested run per C, the required tags
  (`workstream`, `git_commit`, `git_dirty`, `data_version`, `author`) plus `rules_fingerprint`, the
  `val_*` metrics, the thresholds and the model files, registered as a new version.
  `meta.json` records `mlflow_run_id` and `model_version`.
- **`tune`:** a parent run `tfidf_lr-optuna` with one nested run per trial and the best model
  (alias `challenger`).
- **`evaluate`:** adds `heldout_*` and `test_*` metrics (advice recall and false refusals for
  rules, model and both; macro-F1; share answered; largest bias gaps) and `falsealarm_flagged*` to
  the same run, with the full report. `sensitivity` and `importance` add their reports.
- **Aliases:** `champion` is the model in use, `challenger` a candidate. Earlier versions stay
  registered, so moving the alias back is a rollback.

### Model gate ([`gate.py`](query_router/gate.py), [`gate.json`](query_router/gate.json))

A candidate replaces the champion only if it:

1. has the same guardrail rules and is scored on the same data;
2. meets the floors and ceilings: advice recall ≥ 0.90, answered ≥ 0.85, false refusals ≤ 0.35,
   false-alarm set flagged ≤ 0.50, bias gaps ≤ 0.15 (advice recall) and ≤ 0.25 (false refusals).
   A ceiling the champion already breaks only warns if the candidate is not worse on it; floors
   are absolute;
3. is not worse than the champion beyond the tolerances (advice recall 0.01, macro-F1 0.02,
   answered 0.02, false refusals 0.02, false-alarm set 0.05);
4. is better by at least 0.01 on macro-F1, false refusals or answered;
5. for a new label (`new_labels`, added 2026-12-13 with `premarket`): reaches its bars on its own
   hand-written set (label recall ≥ 0.90, false refusals ≤ 0.05, advice recall 1.0 for
   `premarket`), on the served model. Against a champion without the label, this is the gain of
   rule 4;
6. **seeds** (added 2026-12-13, after seeing results): rules 3 and 4 compare the **mean over the
   served model (data seed 13) and the extra seeds 14–17** (`python -m query_router.seeds`), for
   candidate and champion alike; rules 2 and 5 stay on the served model. For a served
   five-model average (`ensemble.py`) the mean is over the five single models
   (`models/seeds/13` … `17`) and the floors over the average. Why: the unchanged
   champion recipe retrained with seeds 1, 2, 3 scored macro-F1 0.859, 0.846, 0.884 vs 0.889, and
   advice recall 0.985 on two of them, so a single run was within noise of the tolerances. The
   champion's seed mean is in `champion_metrics.json` (`seed_mean`, `seed_runs`; its served
   numbers are unchanged). CI trains the extra seeds and builds the average before the gate
   (about 2 more minutes).

`--promote` then moves the `champion` alias and rewrites `champion_metrics.json`.

### Model registry (Artifact Registry, [`publish.py`](query_router/publish.py))

| | |
|---|---|
| Repository | `vigil-md-models`, generic format, `us-central1`, project `vigil-md-1792696816` |
| Package | `chatbot-query-router` |
| Version | `<rules fingerprint>-<commit>`, e.g. `5d1584bb53b3-eeb32c6` |
| Files | `model.joblib`, `meta.json`, `manifest.json`; router B also `model.onnx` (91 MB) and `tokenizer.json`, flat next to them (no torch weights) |
| Manifest | package, version, git commit, rules fingerprint, `approved_model_version` (the MLflow version the gate approved), the MLflow run that built the files, test metrics, SHA-256 of each file, publish time |

`publish.py` uploads only when all of these hold:

- the model, scored again on the test set, matches `champion_metrics.json` (within 0.0001) under
  the same rules and data;
- the working tree is clean, so the model can be rebuilt from its commit (a refusal lists the
  files);
- the version does not exist yet (publishing again does nothing).

```bash
python -m query_router.publish --model-dir models/baseline --print-only   # check, no upload
python -m query_router.publish --list                                     # published versions
python -m query_router.publish --download <version> --out models/published  # checks SHA-256
```

Exit codes: 0 published, skipped or downloaded; 1 not the approved model; 2 bad input; 3 gcloud
failed. Every version is kept, so a rollback deploys an older version.

### CI/CD

| Workflow | Runs on | What it does |
|---|---|---|
| `.github/workflows/tests.yml`, job `chatbot-models` | Pull requests and pushes to `main` | Unit tests; installs CPU-only torch for router B; retrains the router; `gate --regression-only` against `champion_metrics.json`; ONNX vs torch check (`VIGIL_REQUIRE_ONNX_CHECK=1`: fails instead of skipping) |
| `.github/workflows/chatbot-publish.yml` | Pushes to `main` that touch the chatbot or the website, or by hand | Unit tests; retrain (CPU-only torch); gate; ONNX vs torch check; approval check; keyless GCP sign-in; publish to Artifact Registry; lists the versions on the run page; keeps the run's MLflow store as artifact `mlflow-ci` (90 days) |

- **Regression mode:** a retrain of the same recipe cannot beat itself, so no gain is needed;
  floors and tolerances fail the build, ceilings show as warnings. A change that makes the router
  worse cannot merge or be published.
- **Keyless sign-in:** Workload Identity Federation (pool `github`, provider `vigil-md-repo`,
  accepting only this repository) lets the workflow act as `vigil-md-ci-publisher`, whose only
  permission is writing to `vigil-md-models`. The repository variables `GCP_WIF_PROVIDER` and
  `GCP_PUBLISH_SA` name them; no key is stored. Without them the workflow stops before publishing
  and says so on the run page.
- **Alerts:** GitHub e-mails the person who pushed when a run fails.

## Query layer

[`query_layer/`](query_layer/) fetches the facts for an answer with fixed, parameterized SQL on
the daily summary tables, built by `Data-Pipeline/scripts/warehouse/build_summaries.py`.

```python
from query_layer import BigQueryBackend, Budget, device_summary, narratives, identity
backend = BigQueryBackend()                 # dataset: VIGIL_BQ_DATASET (default vigil_md_prod)
budget = Budget()                           # one per question (cap 0.5 GB)
device_summary(backend, "device", "dev:f0cdc15b4d63", budget)   # entity, counts, problems, recalls
narratives(backend, "product_code", "OZD", budget=budget, event_types=("Death",))
identity(backend, "device", "dev:f0cdc15b4d63", budget)         # who makes it
```

An **entity** is `(entity_type, entity_id)`, the same in the summary tables and the search index:

| `entity_type` | `entity_id` | Its reports |
|---|---|---|
| `device` | `dev:` + 12 hex (GUDID records grouped by company and brand) | MAUDE rows with one of its UDIs (exact UDI links) |
| `product_code` | the FDA product code, e.g. `LZG` | MAUDE rows with that product code |
| `manufacturer` | `manufacturer_name_norm`, e.g. `respironics` | MAUDE rows with that name |

| Function | Returns | Reads |
|---|---|---|
| `device_summary` | `entity` (title, company, product codes, `found`); `counts` (total, by event type, by year) and `counts_note`; `problems` (top 10 device and patient terms, `no_harm_reports`); `recalls` (total, newest 50 with class, reason, root cause, action); with `premarket=True` (the website's pages, not the chatbot) also `premarket` (total, `pma_total`, a `note` on what the rows rest on, and up to 50 submissions: PMAs first with the original approval's details, then 510(k), HDE, De Novo and other numbers), `null` when the dataset has no `entity_premarket` (checked once per 5 minutes, table metadata) | `entity_catalog`, `entity_counts`, `entity_problems`, `entity_recalls`, `entity_premarket` |
| `narratives` | up to 5 excerpts (about 600 characters), one per event type in turn, newest first; `event_types` keeps only the types a question names (death, injury, malfunction) | `entity_reports`, then `maude_text` for those reports |
| `identity` | a device's GUDID name, company, model numbers, product codes; for a product code or manufacturer, its catalog entry | `device_catalog` or `entity_catalog` |

- **One partition per lookup:** every query filters on `bucket` (`config.entity_bucket`, the same
  function as the pipeline's), `entity_type` and `entity_id`. A device summary reads under 1 MB;
  BigQuery bills at least 10 MB per table, so a typical question bills 40–50 MB on PROD.
- **Safety:** the entity is always a bound parameter, and every statement is checked to be a
  single read-only `SELECT`.
- **Cost guard:** a step's queries are dry-run first (free); if together they would exceed what the
  question has left (`MAX_GB_PER_QUESTION`, 0.5 GB), nothing runs (`QueryBudgetExceeded`). Each
  job's `maximum_bytes_billed` is the budget left minus the other jobs' estimates.
- **Speed:** a step's dry runs and queries run in parallel; each table's last-modified time is
  cached for 5 minutes.
- **Sources:** every result carries the queries run (SQL, parameters, bytes) and the tables'
  last-modified times.
- **Settings:** [`config.py`](query_layer/config.py). `python -m query_layer.estimate
  --entity-type device --entity-id dev:f0cdc15b4d63` prints what each query would read (free).

## Device search

[`device_search/`](device_search/) finds entities from what people type. The website's search box
and the chatbot share it. It runs on a local SQLite file (`data/search/<dataset>.sqlite`, not in
git) built from `entity_catalog` and `device_catalog`; searching costs nothing. The file is opened
read-only, and each API thread reads it through its own connection: one shared connection gave
errors and an incomplete Excel file under load (`Deployment/Load-Testing/README.md`, 2026-11-30).

```python
from device_search import DeviceIndex
index = DeviceIndex.open("vigil_md_dev")
index.search("dreamstaton")                    # ranked devices, manufacturers, product codes
r = index.resolve("How many deaths were reported for the dreamstaton?")
r.status       # resolved | several ("X vs Y") | ambiguous (bot asks which) | none (bot asks)
device_summary(backend, **index.query_key(r.matches[0]), budget=budget)
```

**FDA premarket approvals (index version 6):** `pma` holds every PMA decision (originals and
supplements, without the long `ao_statement` text), `pma_entries` (+ the trigram table `pma_fts`)
one entry per PMA number for the search box, and `pma_devices` which site devices cite each PMA
(from `entity_premarket`). `DeviceIndex.search_pma()` and `pma_record()` serve `/api/search` and
`/api/pma/<number>`. A dataset without `pma` and `entity_premarket` (before the PMA rollout, or
`vigil_md_dev`) gets empty PMA tables and a note; an older index file has no PMA tables and returns
nothing. On `vigil_md_prod_pmadev` (2026-12-13): 1,755 PMAs, 57,624 decisions, about 17 MB of the
file; the build read 0.309 GB (0.290 GB without PMA); searches took up to 20 ms.

**For the chatbot's rankings (index version 5):** `entity_years` holds each entry's reports per
year and event type (from `entity_counts`, the same confident counts as the device pages; about
0.01 GB more per build), and `product_codes` FDA's name for every product code. The names come from
[`product_codes.json`](device_search/product_codes.json), a dated snapshot of openFDA's device
classification (7,106 codes, FDA date 2026-11-30), refreshed with `python
scripts/fetch_product_codes.py` (public download, no API key). [`device_types.py`](device_search/device_types.py)
turns a device type in a question into product codes: "product code LZG"; then
[`device_types.json`](device_search/device_types.json), hand-checked types FDA's names do not
say word for word (cpap → BZD; cgm → QBJ, MDS, …; hip implant → every "Prosthesis, Hip, …" code);
then FDA names that contain every word (at most 25 codes). A lone code that is also a type word
is read as the type: "cgm" and "icd" are FDA codes for an immunology test and a stain.

**Entries:** every device, product code and manufacturer in `entity_catalog`, with the query
layer's `entity_type` and `entity_id`. Devices also carry their model numbers and UDIs.
[`aliases.json`](device_search/aliases.json) maps names users type to names in the data
(Philips → Respironics). Since index version 3 the file also holds every recall (`recalls`
table, one row per recall product, from `recall` joined to `enforcement`) for the recall finder;
see [Recall finder and exports](#recall-finder-and-exports-apiexportpy-export). The dev index grew
from 1.5 to 2.0 MB (273 recalls); the PROD growth is measured at the final check.

**Matching:** words in names and model numbers, with typos, 4-letter prefixes and plurals allowed;
a device's company name counts slightly less, so "medtronic" ranks manufacturers first and
"philips dreamstation" finds the device. Candidates come from a trigram index (up to 3,000); words
under 3 letters ("go", "g6") are pre-selected by SQLite. Equal scores rank by report count.

**Resolving a question:**

1. A UDI (8–14 digits) wins, then a known product code in capitals. Capital words people write
   anyway ("FDA", "PMA", "MRI", "LVAD": `COMMON_CAPITALS`) count as a code only after "code"
   ("product code FDA"); before 2026-12-14, "Is the Micra FDA approved?" resolved to product code
   FDA.
2. Device words are the question's words without question, judgement and pronoun words or years,
   premarket words ("approved", "cleared", "510k", "supplement"), days, months and "just";
   parts of hyphenated names ("V-Go") and a capitalised word or one-digit model number after a
   name word ("DreamStation Go", "HeartMate 3") are kept.
3. "X vs Y", "X and Y" and lists resolve each part ("several"). In a comparison (compare, vs,
   versus, both, each, "which has more") whose parts each find something but not one device each,
   the bot asks which one is meant for the unclear part ("DreamStation and t:slim X2": which t:slim
   X2?) instead of searching the joined phrase. A name with "and" in it ("Smith and Nephew") still
   resolves as a whole first; known limit: when the joined phrase resolves ("Impella and breast
   implants" -> one breast implant), it wins.
4. A question with several sentences is answered by the one clause that names a device with all
   its words when the other clauses find nothing, so a sentence about why the user asks ("Our
   contract is up for renewal;") does not hide the device.
5. The top match is taken when it is alone; when the one entry whose whole name was typed ties
   with longer names; when the same device is listed again under its company's name with 3× the
   reports; or when it has 3× the reports of an equal match from the same company and 20× those of
   one from another company. Otherwise the bot shows up to 3 matches and asks. Matches under 0.80
   are not offered.
6. A phrase that does not resolve is retried with only the words that match an entry
   confidently; a word with a digit is never dropped, and the retry counts only if it resolves to
   a device (an unknown model name never turns into its company).
7. A long question that still finds nothing or only a choice ("Could you kindly provide a summary
   of the adverse event history for the HeartMate 3?") is retried with the names as written: runs
   of capitalised or numbered words ("Medtronic Guardian 4", "Plum 360"), without a plain
   sentence-first word ("Would"), `COMMON_CAPITALS` or submission numbers ("510(k)", "K241837").
   Each run is tried whole, then shorter parts, longest first (at most 12 searches per question);
   one word alone from a longer run only if it is rare (in at most 50 index entries: "Navitor" yes,
   "One" no). A result counts only if it is a device whose name or company has every word of the
   part, so a typo-tolerant match ("Write" → wego) is not taken. If a rare name finds nothing, the
   first result stays, so the bot does not answer for only one of two named devices. Different
   devices from different runs are offered as a choice. Comparisons are not retried.
   Measured on all 860 questions in `data/test/*.jsonl` with the `vigil_md_prod_pmadev` index
   (2026-12-14): 237 results changed, from none 162 / resolved 54 / ambiguous 19 / several 2 to
   resolved 206 / none 16 / ambiguous 14 / several 1. Median time per question 298 → 329 ms, the
   slowest 5% about 2.0 s both before and after (laptop, local SQLite). Known limit: wrong matches
   from the word search (steps 2–6) remain ("Bard IVC filters" → a Bard feeding tube, "stryker hip" → a Stryker saw).

**Report counts for devices are exact UDI links plus matching-model links.** A report with a UDI
counts for its device by UDI. A report without a usable UDI counts for a device when the matching
model linked it (`entity_reports.link_method = 'model'`, `entity_counts.model_reports`). The
answer then shows the split in plain words, without the word "model": "1,240 reports in FDA MAUDE
(1,050 with this device's UDI, 190 matched by device details)", or "…, matched by device details,
not by UDI" when no report has a UDI. Each event type shows its matched share ("4,502 deaths
(1,020 matched)"). The footer says that reports without a UDI were matched by manufacturer, model
and catalog number and product code, and that a match can be wrong; `counts_note` (shown on the
website next to the total) says the same. Without model links the text is unchanged ("linked by
UDI"). A report whose details also match another device (the matching model matched one reported
device to two or more devices) is a **possible match**: never in a total, so it is never counted
on two devices, but shown apart: "**Possible matches:** 12 reports may also be about this device:
their details match this device and PENTAX (HOYA CORPORATION) or 2 other devices, so they are not
counted here." (`counts` section and, with no other reports, after the headline), and the same in
`counts_note` (`entity_counts.possible_reports`, from `entity_possible_reports`). The other
devices (up to `POSSIBLE_OTHERS` = 3, most shared reports first) come from one more query, run
only for a device with possible matches (`queries.possible_devices`, one partition), and their
names from the search index (`DeviceIndex.titles`, no BigQuery); a device the index does not hold
is counted in "N other devices", and without any name the text says "another device". The device
page JSON also has `possible_others` ([{id, title, subtitle, reports}]) and
`possible_others_total`. Reports without a UDI also count under the product code and manufacturer. The `counts`
query selects `* EXCEPT (bucket, entity_type, entity_id)`, so it also works on summary tables
built before `model_reports` existed.

```bash
python -m device_search.build_index --no-pma                                # vigil_md_dev (no PMAs)
python -m device_search.build_index --dataset vigil_md_prod --estimate-only # about 0.15 GB
python -m device_search.build_index --dataset vigil_md_prod                 # 712 MB file
```

| Index | Devices | Manufacturers | Product codes | UDIs |
|---|---|---|---|---|
| `vigil_md_dev` | 838 | 220 | 5 | 8,155 |
| `vigil_md_prod` | 337,729 | 19,519 | 3,805 | 5,258,174 |

Rebuild the index after the summary tables change (daily on PROD).

## Answers (chatbot v1)

[`answer/`](answer/) is one chatbot turn: a question in, an answer with sources out.

```python
from answer import pipeline
bot = pipeline.Chatbot.open("vigil_md_dev")   # router model, search index, BigQuery
out = bot.answer("Was the DreamStation recalled, and why?")
out["text"]       # the answer (Markdown)
out["status"]     # answered | refused | help | scope | unclear | need_device | not_found |
                  # ambiguous | budget | error | pma | premarket_number
out["sections"], out["sources"], out["entities"], out["budget_gb"]
out["template_fingerprint"], out["rules_fingerprint"]
bot.answer("Any deaths?", entity=("device", "dev:f0cdc15b4d63"))   # from a device page
bot.answer("DreamStation", context={"previous_question": "are there any deaths associated to this",
                                    "previous_status": "need_device", "entity": None})
```

- **Order:** the fixed reply (the medical refusal first when facts were also asked), then per
  entity a headline and the sections asked for (identity, counts, problems, recalls,
  narratives), then the disclaimer, the UDI note for devices and the sources.
- **Premarket questions** (label `premarket`): a device's answer gets a premarket section (PMA
  approvals first with the original decision, then 510(k), HDE, De Novo numbers from its GUDID
  records). A PMA number ("What is P970003?", "P970003/S002") is answered from the search index
  without BigQuery (status `pma`; the website links the PMA page); a number the index does not hold
  is `not_found`. A PMA number inside another question ("How many deaths for devices approved
  under P150033?", "compare P180008 and P170011") stands for the site devices that cite it: one
  device per number is answered or compared, a number with several devices gets "which one?" (top
  3 by reports), a number no site device cites gets the PMA answer. The number is read *before*
  the device search, which is typo-tolerant and matched P numbers to unrelated model numbers
  (P150033 to a face mask; preview, 2026-12-14). Known limit: a question naming a device and a
  PMA number together answers only the number's devices. A 510(k), De Novo or HDE number (`K213456`, `DEN180044`, `HDE H200003`) gets status
  `premarket_number`: what kind of number it is and the link to FDA's database for it, since this
  service holds PMA records only. Glossary entries explain PMA, supplements, 510(k), De Novo, HDE
  and "PMA vs 510(k)".
- **Templates** ([`templates.py`](answer/templates.py)): every sentence in one file;
  `templates_fingerprint()` changes with any wording. Tests reject judgement or advice words
  (with their inflections) in every template and in fully rendered answers. Report text and recall
  reasons are quoted from the FDA as they are.
- **A device with no label:** when the router finds no label and no advice but the question names
  one device (or comes from a device page), the device's summary is shown after a short note.
- **An event word with no label:** a question that names deaths, injuries or malfunctions ("are
  there any deaths associated to this") is a counts question even when no label passed its
  threshold (`rule_hits`: `event_word_counts`): with a device it gets the counts, without one the
  bot asks which device ("dead" is left out: "the pump went dead" is a malfunction).
- **Short-term memory (one turn back):** the browser keeps its last finished turn and sends it as
  `context` (`previous_question`, `previous_status`, and `entity` when that answer had exactly one
  found entity) with a question that has no page entity. The server stores nothing. Rules in
  `Chatbot.answer`, in this order:
  1. An explicit `entity` (device page, "ambiguous" choice) wins; `context` is ignored.
  2. The new question is routed as always: help, scope and refusal replies are final, so context
     never turns a refusal into an answer.
  3. **Pending question:** the previous answer was `need_device` or `unclear`, the new message
     has no label and no event word, and its search resolves exactly one entry: the previous
     question is answered about that entry (routed again, so its refusal still applies).
     `context_used`: `previous_question`. "are there any deaths associated to this" → "Which
     device?" → "DreamStation" gives DreamStation's death counts.
  4. **Carry-over:** the new question names no device (search `none` with an empty phrase), has
     a label or an event word, and `context` has an entity: that entity is used ("ok" or
     "thanks" alone gets "I'm not sure what you're asking", not a summary). `context_used`: `entity`. "what about
     recalls?" after an answer about the DreamStation gives its recalls. A device named in the
     new question wins, and a name that is not found still gets "not found".
  5. Otherwise the question is answered on its own (`context_used`: null).
  The website shows "About: DreamStation (from your previous question)" when `context_used` is
  set; Clear (or a reload) drops the memory. Known limit: rule 3 accepts any single entry the
  search resolves (a device, a company or a product code), as the "Which device?" reply asks for
  any of the three.
- **Report texts over the cost cap:** fewer candidates are read (the 2n, then n newest reports),
  then one event type at a time (deaths, injuries, malfunctions, skipping a type without texts),
  with a note; only if nothing fits, a cost-limit message. Each refused try is a free dry run. A
  report-texts question on a large device bills about 0.35 GB (2026-11-22), a normal question
  about 40 MB.
- **Edge cases**, each a fixed reply: no device named, device not found, several close matches,
  comparisons (one block per device, at most 3, no ranking), no reports, over the cost cap,
  BigQuery unreachable.
- **Writing rules:** "N reports describe…", never a safety judgement; MAUDE counts reports, not
  failure rates; device counts say "linked by UDI"; `(B)(4)` and `(B)(6)` in narratives mean text
  withheld by the FDA.

### End-to-end evaluation

[`answer/evaluate.py`](answer/evaluate.py) runs the reference questions through the whole chatbot
and checks the status, the device named, the refusal and the sections. Results go to MLflow
experiment `chatbot/answer-v1` (router version, rules and template fingerprints, index, cost),
with accuracy per device type, event type and advice/no-advice question.

```bash
python -m answer.evaluate --dataset vigil_md_dev                                    # e2e_dev.jsonl
python -m answer.evaluate --dataset vigil_md_prod --e2e data/test/e2e_prod.jsonl    # PROD index needed
```

On `vigil_md_dev` (48 questions): 87.5% correct (status, device and refusal all right), refusal
placed correctly 97.9%, about 1.2 s per question. `pytest -m integration
tests/test_answer_integration.py` fails below 80%.

## API ([`api/app.py`](api/app.py))

FastAPI around the device search, the query layer and the chatbot.

| Endpoint | Returns | BigQuery |
|---|---|---|
| `GET /api/health` | status, dataset, rules and template fingerprints, index build time, `model_version` (the published router version) | none |
| `GET /api/search?q=<2-200 chars>&limit=<1-25>` | `{query, hits, summary, pma}`; each hit has `id, kind, entity_id, title, subtitle, reports, deaths, injuries, product_codes`; `pma`: up to 5 matching premarket approvals (an exact PMA number such as `P970003` or `P970003/S002`, else device name, generic name, applicant, product code), `[]` for an index without PMA data | none |
| `GET /api/entity/<kind>/<entity_id>` | `device_summary(premarket=True)` of one entity (device page), with `premarket`: the page's premarket submissions (see [Query layer](#query-layer)); `null` while the dataset has no `entity_premarket` table | about 40–60 MB billed |
| `GET /api/pma/<number>` | one FDA premarket approval from the search index: `pma` (the original approval), `decisions` (original first, then supplements newest first, up to 2,000) with `decisions_total`, and `devices` (site devices whose GUDID records cite it, most reports first, up to 100) with `devices_total`; 404 `not_found` for a number the index does not hold | none |
| `POST /api/answer` `{"question": "<1-1000 chars>", "entity": null or {"entity_type", "entity_id"}, "context": optional {"previous_question": "<1-1000 chars>", "previous_status": "<1-40 chars>", "entity": null or {"entity_type", "entity_id"}}, "about": optional title}` | `Chatbot.answer()`, plus `context_used` (null, `previous_question` or `entity`; see [short-term memory](#answers-chatbot-v1)) | as needed, capped at 0.5 GB (0.25 GB on Cloud Run) |
| `POST /api/auth/register` `{"username", "password", "full_name"?}` · `POST /api/auth/login` (form fields) · `GET /api/auth/me` · `DELETE /api/auth/me` `{"password"}` | an account and its recovery code; a token; who am I (and whether the account has a recovery code); delete the account and its history (see [Accounts and history](#accounts-and-history)) | none |
| `POST /api/auth/reset` `{"username", "recovery_code", "new_password"}` · `POST /api/auth/recovery-code` `{"password"}` · `POST /api/auth/password` `{"current_password", "new_password"}` | a forgotten password reset with the recovery code (no login; returns a new code); a new code (logged in); a new password (logged in; returns a new token) | none |
| `GET /api/history?limit=20` · `POST /api/history/searches` `{"query"}` · `DELETE /api/history` | the logged-in user's questions with answers, device pages and searches; save a search; delete it all | none |
| `GET`/`PUT`/`DELETE /api/watchlist` `{"devices", "companies"}` · `POST /api/watchlist/email` `{"email"}` · `POST /api/watchlist/confirm` · `/unsubscribe` `{"token"}` | up to 20 devices and 10 companies; the weekly e-mail's address (a confirmation link is e-mailed); the links' actions (no login) — see [Watchlist and weekly e-mail](#watchlist-and-weekly-e-mail) | none |

- **No SQL leaves the API:** every `sources` list is trimmed to `{query, tables}`.
- **Errors are JSON with a status:** 404 `not_found`, 413 `budget`, 503 `error` (BigQuery
  unreachable), 422 bad input, 429 `rate_limited`.
- **Rate limit:** questions and device pages, 30 a minute per visitor
  (`VIGIL_RATE_LIMIT_PER_MINUTE`); search is not limited. The visitor's address is the last
  `X-Forwarded-For` entry, the one Cloud Run adds (`api.auth.client_address`); the earlier entries
  are written by the visitor and ignored. Behind an external load balancer, which adds two
  entries, this would have to change.
- **Questions are not logged.** Each answer writes one monitoring event with numbers and labels
  only; see [Monitoring events](#monitoring-events-apieventspy). Only for a logged-in user, the
  question and its answer go into that user's own history ([Accounts and history](#accounts-and-history)).
- **Website:** `VIGIL_WEB_DIST=<dist/>` serves the front end from `/`; any non-API path returns
  `index.html`, so device links work when opened directly; unknown `/api/...` paths stay JSON 404s,
  and nothing outside `dist/` is read. `VIGIL_CORS_ORIGINS=http://localhost:5173` allows the
  front end's dev server.
- **Startup:** the server loads the chatbot (router, search index, BigQuery client) and runs one
  search and one routing before it accepts requests, and logs the step times
  (`"event": "startup"`). Before, this happened on the first request: in the Cloud Run logs
  (10–19 Nov) the first search or answer after a container start took 15–37 s, and two answers
  timed out at 60 s. Cloud Run's default startup check waits for it. `VIGIL_WARM_UP=0` skips it.
  It does not remove the wait when the service starts from zero (min-instances 0); only
  `--min-instances 1` does that (about $0.65 a day; used on demo days).
- **Caches:** BigQuery results are kept until a table they read changes (its last-modified
  time, checked at most every 5 minutes), so a repeated device page or answer costs nothing
  and needs no BigQuery round trip (`VIGIL_RESULT_CACHE`, default 2,000 results; 0 turns it
  off). The cache key is the SQL and its parameters, never the question. Search results
  (2,000) and word similarities (200,000 pairs) are cached in memory too: on the PROD index,
  10 new searches took 3.2 s before and 2.3 s after on a laptop, a repeated search about 1 ms.
  Each container has its own caches; they start empty after a deploy or a cold start.
- **Typical latency** on `vigil_md_dev`: a device page 1.6–2.8 s, a counts or recall answer
  1.3–1.8 s, a narratives answer about 4 s.

```bash
VIGIL_BQ_DATASET=vigil_md_dev VIGIL_ENABLE_DOCS=1 uvicorn api.app:app --port 8000
curl 'localhost:8000/api/search?q=dreamstation'
open http://localhost:8000/api/docs          # the docs page is off unless VIGIL_ENABLE_DOCS=1
```

### Accounts and history

Optional accounts ([`api/auth.py`](api/auth.py), [`api/history.py`](api/history.py)): everything
on the site works without one; an account adds a History page.

- **What is kept:** for a logged-in user only, each question with its answer, each device page
  opened and each search a result was opened from. Nothing for visitors who are not logged in.
  Entries are deleted after **15 days** (a bucket lifecycle rule), and the user can delete them
  (`DELETE /api/history`) or the whole account (`DELETE /api/auth/me`, with the password) at any
  time. The sign-up and History pages say so.
- **Passwords** are stored only as bcrypt hashes (12 rounds; one check takes about 0.18 s on a
  laptop). An unknown username and a wrong password get the same reply.
- **Forgotten passwords: recovery codes.** Accounts have no e-mail address, so there is no reset
  link. Each new account gets a recovery code (16 characters such as `7KQ2-M9XD-4TRP-WB6H`, no
  0/O or 1/I/L; about 79 bits), shown once with instructions to save it; only a bcrypt hash is
  stored. `POST /api/auth/reset` sets a new password with it; the code is then used up and a new
  one is returned. Wrong codes count as failed log-ins (same limits) and an unknown username, an
  account without a code and a wrong code get the same reply. A logged-in user can make a new
  code (`POST /api/auth/recovery-code`, with the password) or change the password
  (`POST /api/auth/password`). Accounts made before codes existed have none until they make one.
  Without the code a password cannot be reset: the user makes a new account.
- **Ending log-ins:** a reset or password change raises the account's session number, which every
  token carries, so older tokens stop working (the password change returns a new token for the
  tab it was made in). The account's random id stays, so history and the watchlist are kept.
  Tokens from before session numbers count as number 0.
- **Tokens:** JWTs signed with `VIGIL_JWT_SECRET`, valid 60 minutes (`VIGIL_TOKEN_MINUTES`), kept
  in the browser's memory only. Each account has a random id the token carries: tokens of a
  deleted account stop working, also when the name is registered again.
- **Limits** (separate from questions): log-ins 5 a minute per address, 5 failed log-ins per
  username in 15 minutes, sign-ups 5 an hour per address (`VIGIL_AUTH_LOGIN_PER_MINUTE`,
  `VIGIL_AUTH_FAILED_LOGINS`, `VIGIL_AUTH_FAILED_WINDOW_MINUTES`, `VIGIL_AUTH_REGISTER_PER_HOUR`).
  Counters are per instance (up to twice the limit with 2 instances; reset on restart). On a
  shared network, such as an expo's Wi-Fi, everyone may share one address: raise them for the day.
- **Where:** online (`VIGIL_USER_BUCKET`) in the private bucket `vigil-md-1792696816-users`:
  `users/<name>.json` and `history/<uid>/<kind>/…json` (under the account's random id, so a
  reused name never sees an old account's history); the runtime account needs Storage Object
  User on it (creating, reading, overwriting and deleting objects). A password or code change
  rewrites `users/<name>.json` only if nobody changed it since it was read (otherwise "try again"). On a laptop or in tests, SQLite
  (`VIGIL_USER_DB`, default in memory).
- **Online without `VIGIL_JWT_SECRET`** accounts are switched off (503 "Accounts are not available
  right now"), an error is logged, `/api/health` reports `"accounts": false`, and the deploy check
  fails that revision. The rest of the site keeps working. On a laptop a random key is used.
- **Sessions:** the website keeps the login token in the tab's `sessionStorage` (since
  2026-12-04): a reload keeps the user logged in; closing the tab (unless the browser restores
  tabs) or the token's expiry ends it. No cookie; the API is unchanged.

```bash
VIGIL_BQ_DATASET=vigil_md_dev VIGIL_USER_DB=/tmp/vigil-users.db VIGIL_JWT_SECRET=local-test-secret \
  uvicorn api.app:app --port 8000
```

### Watchlist and weekly e-mail

[`api/watchlist.py`](api/watchlist.py), [`api/digest.py`](api/digest.py), [`api/mail.py`](api/mail.py):
a logged-in user follows up to **20 devices and 10 companies** (Watchlist page) and can get one
e-mail a week about them.

- **The address is confirmed first:** `POST /api/watchlist/email` e-mails a link valid 48 hours
  (3 such e-mails an hour per account). Nothing else is sent until it is clicked. The link opens a
  page with a button that posts the token: mail scanners open links on their own. Every digest has
  a "Stop these e-mails" link (an HMAC of uid and address with `VIGIL_JWT_SECRET`, so changing the
  address ends old links).
- **Changing the address:** the new one waits as `pending_email` until its link is clicked; the
  digest keeps going to the confirmed address meanwhile, and goes on if the link is never clicked.
  Entering the confirmed address again cancels the change (no e-mail, no confirmation used up).
  "Stop these e-mails" clears both.
- **What a digest holds:** reports and recalls that *first reached our warehouse* since the user's
  last digest (`first_loaded_at`), not by FDA date: openFDA publishes weeks after it. Each
  watchlist keeps `digest_through`: confirming the address sets it to 7 days before, and each run
  that handles the user (sent, or nothing new) moves it to the run's time. A failed run leaves it,
  so the next digest includes what was missed; no window starts more than 28 days back. Per item
  the e-mail gives the new counts and the newest 5; the PDF lists them, at most **20 pages**: rows
  are cut evenly per item until it fits, and a line says how many were left out. BigQuery returns
  at most 500 new rows per item and run (the count still covers all). Users with nothing new get
  no e-mail.
- **Cost:** users with the same window start share one query per table (`new_recalls_many`,
  `new_reports_many`): normally all of them, so two queries per weekly run, 10 MB minimum each; a
  few more after a failed run. Capped by `VIGIL_DIGEST_MAX_GB` (1).
- **Kept:** `watchlists/<uid>.json` in the accounts bucket (SQLite on a laptop). The list stays
  until the user removes it or deletes the account; the address until they remove it, click "Stop
  these e-mails" or delete the account. Not covered by the 15-day history rule.
- **Confirmation e-mails are limited** to 3 an hour per account, counted in memory per running
  server. The e-mail asks for nothing and says to ignore it if unexpected.
- **Runs:** Cloud Run job `vigil-md-digest` (`python -m api.digest`), started on Wednesdays at 04:00
  New York time by Cloud Scheduler (`vigil-md-digest-weekly`, set up on 2026-12-04); setup in [Deployment/README.md](../../Deployment/README.md).
- **Mail:** Gmail SMTP (`SMTP_USER`, `SMTP_PASSWORD`, an app password). `VIGIL_MAIL_OUTBOX=<folder>`
  writes `.eml` files instead of sending: use it on a laptop.

```bash
VIGIL_USER_DB=/tmp/vigil-users.db VIGIL_JWT_SECRET=local-test-secret VIGIL_MAIL_OUTBOX=/tmp/outbox \
  uvicorn api.app:app --port 8000          # confirmation e-mails land in /tmp/outbox/*.eml
```

### Monitoring events ([`api/events.py`](api/events.py))

Every `POST /api/answer` that reaches the chatbot writes one JSON line on stdout
(`"message": "router_decision"`). Cloud Run sends it to Cloud Logging, which stores the fields
as `jsonPayload`, so no deploy setting changes. Requests rejected before the chatbot (422, 429)
write none. These events are the input for model monitoring: label mix, `out_of_scope` share,
top score and unknown-word share compared with the router's test-set baseline.

| Field | Meaning |
|---|---|
| `request_id`, `ts`, `schema_version` | one id per answer, UTC time, event format (1) |
| `model_version`, `approved_model_version`, `rules_fingerprint`, `template_fingerprint`, `dataset` | which router (published version, and the MLflow version it was approved as), rules and templates answered |
| `status`, `reply_kind`, `labels`, `rule_hits` | the decision; `rule_hits` are pattern names; `status` is `exception` if the chatbot raised |
| `scores`, `top_score`, `unclear` | router score per label |
| `unknown_word_share` | share of the question's words not in the router's word vocabulary (drift signal) |
| `question_chars`, `question_words` | size of the question |
| `entity_given`, `entity_types_found`, `n_entities` | device page or not; entity *types* found |
| `context_used` | short-term memory rule used: null, `previous_question` or `entity` (never the previous question's text) |
| `budget_gb_spent`, `latency_ms` | BigQuery GB used, time in the chatbot |
| `trace` | the request's Cloud Trace id, so the event nests under its trace in Cloud Logging; `None` off Cloud Run |


- **Never in an event:** the question text, the previous question sent as `context`, the search
  phrase, entity ids, the answer text, the visitor's address or any header that identifies them.
  Tests check this with a question that contains a name. The one header value an event carries
  is `trace`, a request id Cloud Run generates; it identifies a request, never a person.
- **Monitoring cannot break an answer:** an error while writing the event is logged and the
  answer is returned as usual.
- **In BigQuery:** the log sink `vigil-md-monitoring-events` (created 2026-11-19) copies the
  `router_decision` and `startup` events of the `vigil-md` service into the dataset
  `vigil_md_monitoring` (partitioned by day, rows deleted after 400 days). The sink's account can
  write to this dataset only. Undo: `gcloud logging sinks delete vigil-md-monitoring-events` and
  `bq rm -r -d vigil-md-1792696816:vigil_md_monitoring`.
- **Question text is not stored** anywhere in monitoring; the daily drift check below works on
  the labels and numbers only.
- **Search terms** (`GET /api/search?q=`) are in the URL, so Cloud Run's request log has them
  (device and company names).

### Drift check ([`monitoring/`](monitoring/))

Compares a window of monitoring events with a baseline of the same router. No BigQuery, no cost.

```bash
python -m monitoring.baseline --model-dir models/published   # baseline from the test set (bootstrap)
python -m monitoring.baseline --from-events reference.jsonl  # baseline from normal traffic (production)
python -m monitoring.baseline --from-bigquery --days 28 --estimate-only   # the same from BigQuery: dry run
python -m monitoring.baseline --from-bigquery --days 28      # reads the window (cap --max-gb 0.1)
python -m monitoring.drift --events events.jsonl --out report.json
```

- **Checks** ([`stats.py`](monitoring/stats.py)): PSI (Population Stability Index) of `top_score`,
  `unknown_word_share` and `question_words`; absolute change of each label's share, the refusal
  share and the unclear share. Limits in [`thresholds.json`](monitoring/thresholds.json): PSI 0.1
  warns, 0.25 is drift; a label share moving 0.15 (refusals or unclear 0.10) is drift.
- **Result and exit code:** `ok` or `warn` → 0; `insufficient_data` → 2 (fewer than 200 events,
  or none from the baseline's router); `drift` → 3, retraining should be considered.
- **Only the baseline's router is compared:** same rules fingerprint and same
  `approved_model_version` (the MLflow version the router was approved as, from its manifest;
  each event carries it since 2026-12-13). A retrained router keeps the rules fingerprint but gets
  a new approved version; every redeploy of one model gets a new published `model_version` but
  keeps the approved one, so redeploys count as one router. Older events and baselines have no
  approved version and match only each other. After a new router is published, rebuild the
  baseline. A reference window is written only with at least `min_events` events of one router;
  its `model_version` lists the published versions the events came from.
- **Baseline from real traffic (since 2026-12-13):** [`baseline.json`](monitoring/baseline.json)
  is a reference window of 274 router events (the 28 days up to 2026-12-13, router `55c5e4e448f5`,
  the published versions of approved model 15), read from `vigil_md_monitoring` with
  `--from-bigquery` (0.0105 GB billed). The earlier
  baseline came from the hand-written test set (242 questions, about 40% medical-advice questions
  by design): its refusal share was 34% against 13% in real traffic, so the weekly check reported
  drift that was a different kind of question mix, not a change in users. `--model-dir` still
  builds a test-set baseline. Rebuild the window after a new router goes live (at least 200 of
  its events); the thresholds were set before any live traffic and should be reviewed too.
- **Checked with the real router:** the test-set questions as events give `ok`; 240 off-topic
  and non-English questions give `drift` on 8 checks (e.g. unknown-word PSI 5.3).
- **From BigQuery** ([`bq_events.py`](monitoring/bq_events.py)): `--from-bigquery --days 7`
  reads the window from `vigil_md_monitoring.run_googleapis_com_stdout` (dry run first, capped
  at `--max-gb`, default 0.1 GB; a window is a few MB). Before the first event, the table does
  not exist: the result is `insufficient_data` (exit 2) with a note. `--summary` writes a short
  Markdown report.
- **Daily job** ([`.github/workflows/router-monitoring.yml`](../../.github/workflows/router-monitoring.yml)):
  07:30 UTC and by hand (Actions → router-monitoring → Run workflow). Drift fails the run, so
  GitHub e-mails the alert; no decision is a warning; the report is kept for 90 days. It uses its
  own service account `vigil-md-monitor@vigil-md-1792696816.iam.gserviceaccount.com` (created
  2026-11-19: `roles/bigquery.jobUser` on the project, READER on `vigil_md_monitoring` only,
  keyless login for this repository's Actions), named in the repository variable
  `GCP_MONITOR_SA`; until that variable is set it says so and passes. Scheduled workflows run
  from `main` only. Undo: `gcloud iam service-accounts delete <account>` and remove its
  `roles/bigquery.jobUser` binding.
- **Retraining trigger:** on drift the daily job opens one GitHub issue "Router drift detected"
  (label `router-drift`) with the report and a checklist, or comments on the one already open.
  It does not retrain by itself: the router is trained on generated questions, so a retrain
  without new examples gives the same model. The checklist: new templates or slot values for
  the drifted kinds of questions and a fresh hand-written test set, then a pull request (CI
  retrains and gates), then the merge (publish and deploy), then a new baseline. The workflow
  uses GitHub's own token for this run, limited to `issues: write`.

## Recall finder and exports ([`api/export.py`](api/export.py), [`export/`](export/))

A visitor filters recalls (all of them, or one device, product code or manufacturer) and downloads
exactly what they see as a PDF or an Excel file; the search results list downloads too.
`api/export.py` holds the routes (one `include_router` line in `app.py`); `export/` does the
work: `filters.py` (parse and check), `data.py` (rows), `document.py` (what a file holds),
`pdf.py` and `xlsx.py` (the two formats).

| Endpoint | Returns | BigQuery |
|---|---|---|
| `GET /api/recalls?<filters>&page=1` | recall finder: 50 rows per page, `total`, `pages`, the filters, `data_as_of` | none (search index) |
| `GET /api/export/recalls?format=pdf\|xlsx&<filters>` | the recall finder's file | none |
| `GET /api/export/entity/<kind>/<id>?format=json\|pdf\|xlsx&<filters>` | a device page with filters: JSON for the page, or its file (same data function, so the same numbers) | the page's few MB (cost cap 0.5 GB) |
| `GET /api/export/search?q=<2-200 chars>&format=pdf\|xlsx` | the search results list (up to 500 hits, same order as `/api/search`), with each result's MAUDE, recall and enforcement counts | none |
| `GET /api/export/records?q=<2-200 chars>&format=pdf\|xlsx` | "all records" of the 10 results the home screen shows, one sheet per FDA source: the newest 50 recalls of each result, their enforcement records, the newest 50 MAUDE reports of each device result (device, company, date received, report key) | about 20-80 MB on PROD (dry runs 2026-11-27); capped at 0.2 GB, refused above (413) |

**Filters** (repeat a key for several values; unknown values get 422, never an empty file):

| Key | Values | Pages |
|---|---|---|
| `category` | `software`, `design`, `manufacturing`, `component`, `labeling`, `other` | both |
| `class` | `I`, `II`, `III` (about half the recalls have no class: they never match a class filter) | both |
| `status` | `open` (any `Open, …` status), `completed`, `terminated` | both |
| `year_from`, `year_to` | 1990 to the current year (recall date; report year for counts). 13,575 of 59,705 PROD recalls (2026-11-27) have no date: they never match a year filter | both |
| `text` | 2–100 characters, in product, firm or reason (a bound parameter, never SQL text) | both |
| `manufacturer`, `product_code` | a manufacturer id from the search box; a 3-letter code | recall finder |
| `event` | `Death`, `Injury`, `Malfunction` (report counts) | device page |

- **Data:** the recall finder and the search list read the search index; a device page reads
  `device_summary()` plus the recalls query with a higher limit (the same partition). Problems are
  not filtered (they have no year or event type), and the files say so.
- **Data freshness (flagged for review):** the index is built at deploy, so recall finder and
  search files are as fresh as the last deploy; device files read the daily tables. Every file
  prints its "data as of" date (index build time, or the oldest table date).
- **Limits:** a PDF holds at most 1,000 recalls (reasons cut at about 300 characters, at a word,
  with "…"; the full text is in Excel), an Excel file at most 30,000 rows (`XLSX_FILE_MAX`; 100,000
  until 2026-12-04: all recalls in one file took about 20 s on Cloud Run and timed out with several
  at once, load test of 3 Dec). The device page itself still reads up to 100,000 recalls
  (`XLSX_MAX`). Above 10,000 rows the website says the file is large. Over a limit: 413 with
  the count and "narrow the filters", never a silently cut file. Files: 5 a minute per visitor
  (`VIGIL_EXPORT_RATE_LIMIT_PER_MINUTE`); the filtered device JSON uses the page limit (30).
- **Sources on search results:** every hit of `/api/search` carries `recalls` (recalls linked to
  it, the same links as its page: `entity_recalls`) and `enforcement` (of those, with an FDA
  enforcement report) next to the MAUDE `reports`; the site labels each count with its source.
  Both come from the search index (index version 4), so search stays free.
- **Search summary by source:** `/api/search` also returns `summary`: `results`, `maude` (one
  `{kind, results, reports}` per kind of hit present: within a kind no two hits share a report,
  but a company's or product code's reports include its devices', so kinds are never added
  together), `recalls` and `enforcement` (the
  distinct recalls linked to any hit and how many have an enforcement report, from the index's
  `recall_links`: a device and its company often share a recall, and it counts once). `null`
  for recalls/enforcement on an index without the links.
- **Device page summary by source:** `/api/entity` and the filtered device JSON also return
  `source_summary`: `maude_reports` and `recalls` as the page counts them (with filters: what
  matches), `enforcement` (how many of those recalls have an FDA enforcement report, from the
  index; no BigQuery) and `filtered`.
- **Status at a glance** (since 2026-12-17): `/api/entity` and the filtered device JSON also
  return `status`, over all of the entry's records (filters do not apply): `recalls` (`total`,
  `open` = FDA status "Open, Classified", `completed`, `terminated`, and the most serious class,
  first and latest date of the open and of the past recalls) and `reports` (MAUDE `total`,
  `deaths`, `injuries`, `malfunctions`, first and latest year). The recall part comes from window
  columns on the page's existing `entity_recalls` query: the same bytes (dry run 2026-12-17:
  0.32 MB for a company, 0.39 MB for a product code, before and after), no extra query. Every
  `/api/search` hit also carries `open_recalls` (of its recalls, how many are open; from the
  index's `recall_links` and `recalls`, free; `null` on an index without them). Status words
  in PROD (2026-12-17): recall Terminated 44,691, Open, Classified 14,806, Completed 440. Known
  limit: search tags come from the index (rebuilt at each deploy), the page box from the
  summary tables (rebuilt daily), so after a new recall the tag can lag the page until the
  next deploy.
- **Company of a device page** (since 2027-01-01): for a device, `/api/entity` also returns
  `entity.company` (`entity_id`, `title`): the index's manufacturer entry of the device's
  company (`company_norm`, which is the manufacturer entry's id). Left out when the company
  has no page. The assistant uses it to offer the device and its company for the watchlist.
  Two index lookups by key, no BigQuery. In the PROD index (built 2026-12-17) 200,379 of
  340,427 devices (59%) have one; they hold 98% of the devices' MAUDE reports.
- **"All records" file** (`/api/export/records`): deliberately small, at most 10 × 50 rows a
  sheet. Recalls: one `entity_recalls` query for all 10 results; enforcement: the index's
  `enforcement` table (no `scope_text`, which alone would read 0.365 GB); MAUDE: one
  `entity_reports` query for the device results, report key and date received only, so the
  21.5M-row `maude` table is not read. Companies and product codes get no MAUDE rows (they cover
  many devices). Dry run first, at most 0.2 GB, then 413 "open a result's page"; 2 files a minute
  per visitor (`VIGIL_RECORDS_RATE_LIMIT_PER_MINUTE`), on top of the 5-file limit.
- **Each file holds:** the title, when it was made, "data as of", the filters, the row count, what
  the counts mean (the page's `counts_note`), the sources (openFDA, AccessGUDID) and the site's
  "not medical advice" line (PDF header; Excel sheet "About"). Recalls: number, date, class,
  status, firm, product, category, root cause, reason (Excel adds action, product code,
  manufacturer and, on device pages, `matched_by`). Device pages add "Summary", "Reports by year"
  and "Problems". Search list: "Results" (title, kind, company, product codes, reports, deaths,
  injuries).
- **Safety:** Excel never has a formula cell (text written as text, so FDA text starting with `=`,
  `+`, `-` or `@` stays text); PDF text is escaped (`<b>` and `&` print as written); file names come
  from fixed parts only (`vigil-md-recalls-2026-11-25.xlsx`), never the visitor's text, and the
  visitor's text filters are never logged.
- **Characters:** the PDF uses Helvetica, and a 2.6 MB subset of Noto Sans SC
  ([`export/fonts/`](export/fonts/), SIL Open Font License 1.1, see `OFL.txt`; built by
  [`scripts/subset_font.py`](scripts/subset_font.py): the 6,763 GB2312 Chinese characters plus
  Latin extended, Greek, Cyrillic, symbols and CJK punctuation) for characters Helvetica has no
  glyph for; a PDF embeds only the characters it uses. On 2026-11-27 the subset covered every
  PROD character the full 10.6 MB font covers. Control characters are dropped, and a character
  no font has (PROD has ő, ű, ᵀ, ᴹ, ⁰, ∙) prints as its plain form (o, T, 0, ·) or "?", never a
  box; the Excel file keeps the original text.

**Recall categories** ([`device_search/recall_categories.json`](device_search/recall_categories.json))
group the FDA `root_cause` phrase: Software, Design, Manufacturing and process, Component or
supplier, Labeling and packaging, Other or unknown. The list comes from the data: 25 phrases in
`vigil_md_dev` (2026-11-25) and 18 more in `vigil_md_prod` (2026-11-27, 6,046 recalls; all 43 are
mapped). The regulatory phrases (No Marketing Application, Radiation Control for Health and Safety
Act, PMA) are "Other or unknown" on purpose. PROD on 2026-11-27: Other or unknown 18,792,
Manufacturing and process 11,447, Component or supplier 9,652, Labeling and packaging 7,807,
Design 7,678, Software 4,329. A phrase missing from the file is stored as "Other or unknown" and
named in a warning by the index build (a deploy never breaks on a new FDA phrase); with a built
index on the machine, `tests/test_export.py` fails on it.

**Measured on a laptop (2026-11-25), synthetic rows of real size:**

| File | Rows | Time | Size |
|---|---|---|---|
| PDF | 1,000 recalls | 3.9 s | 0.26 MB |
| Excel | 59,705 recalls (all of PROD today) | about 8 s | 2.7 MB |
| Excel | 100,000 rows (the limit until 2026-12-04; now 30,000) | 13.3 s | 5.2 MB |

**Measured on PROD data (2026-11-27, MacBook Air M3, the real index):** Excel with all 59,705
recalls 3.9 s and **15.9 MB** (real reasons and product texts are longer than the synthetic ones);
PDF with the 1,000 newest recalls 1.1 s, 0.45 MB; the search list for "pump" (500 hits) as PDF
and Excel 0.2 s; peak memory 231 MB. The PROD index is 828 MB with the recalls table (712 MB on
2026-11-09 without it). On Cloud Run (1 vCPU, load test of 30 Nov) the largest Excel file took
18 s alone and up to 53 s with 3 at once ([load test](../../Deployment/Load-Testing/README.md)). A Cloud Run
response is limited to 32 MiB, so an Excel file of 100,000 rows (about 27 MB at this
row size; the old limit) would be close to it; the browser waits 60 s for a download, as Cloud Run does.

- **Excel library:** XlsxWriter, not openpyxl: openpyxl's write-only mode took 14.8–16 s for
  59,705 rows and 23–26 s for 100,000 (over the 15 s target). openpyxl stays a test dependency
  (the tests open the files).
- **Excel memory:** sheets go through temporary files: 100,000 rows peaked at about 7 MB of Python
  memory instead of about 450 MB fully in memory, for 13.3 s instead of 10.7 s.
- **Versions:** reportlab 5.1.0 and XlsxWriter 3.3.1, the newest releases at least two weeks old
  on 2026-11-25. reportlab brings Pillow; with the font, the image grows by about 37 MB (installed
  sizes; measure with `docker images` after the build).

## Container ([`Dockerfile`](Dockerfile))

One image holds the API, the website and the router. Build from the repository root; its
`.dockerignore` admits only the files the image copies.

```bash
docker build -f Model-Development/chatbot/Dockerfile --build-arg DATASET=vigil_md_dev -t vigil-md-app:dev .
docker run --rm -p 8090:8080 -v "$HOME/.config/gcloud:/home/app/.config/gcloud:ro" vigil-md-app:dev
curl localhost:8090/api/health
```

| Build argument | Values |
|---|---|
| `DATASET` | the search index copied in: `vigil_md_dev` or `vigil_md_prod` (build it first) |
| `MODEL` | `train` (default): retrain the router from the commit with the pinned versions, as CI does (router B: CPU-only torch in that build stage only; the five seed models and their average, then `publish.py --bundle`). `published`: copy the approved model from `models/published/`, downloaded with `publish.py --download`; the build fails if any file's SHA-256 differs from its manifest |

- The website is built in a `node:22` stage (`npm ci`, `npm run build` with
  `VITE_USE_MOCKS=false`).
- The server stage installs `requirements-serve.txt` only, runs as a non-root user and holds no
  credentials: mount gcloud credentials locally; on Cloud Run the service account is used.
- About 675 MB with the dev index; the PROD index adds 712 MB. Router B adds about 206 MB
  (onnxruntime and tokenizers 118 MB, `model.onnx` 88 MB). In a local amd64 test (2026-11-29)
  the server used 322 MiB after warm-up (154 MiB with the earlier router) and routed a question
  in a median of 4 ms; cold start on Cloud Run is to be measured after deploy.

## Deployment (Cloud Run)

The website and API run as one public Cloud Run service (since 2026-11-29; see "Public access" below).
The whole deployment, monitoring and retraining: [`Deployment/README.md`](../../Deployment/README.md).

| What | Value |
|---|---|
| Project, region | `vigil-md-1792696816`, `us-central1` |
| Image repository | Artifact Registry `vigil-md` (Docker), images tagged by commit |
| Service | `vigil-md`, `https://vigil-md-292904548224.us-central1.run.app`; 0–2 instances, 2 GiB, 1 CPU, 20 requests per instance, 60 s timeout |
| Service account | `vigil-md-chatbot@vigil-md-1792696816.iam.gserviceaccount.com`: `roles/bigquery.jobUser` and READER on `vigil_md_prod` only |
| Router | the published version, e.g. `5d1584bb53b3-eeb32c6` |

**Build and push** (from the repository root; Cloud Run is `linux/amd64`, so on an ARM Mac the
build is emulated, 10–20 minutes):

```bash
gcloud auth configure-docker us-central1-docker.pkg.dev --quiet      # once per machine
cd Model-Development/chatbot
python -m query_router.publish --list                                # pick the version
python -m query_router.publish --download <version> --out models/published
python -m device_search.build_index --dataset vigil_md_prod          # current names, 0.15 GB
cd ../..
TAG=$(git rev-parse --short HEAD)
IMG=us-central1-docker.pkg.dev/vigil-md-1792696816/vigil-md/app:$TAG
docker buildx build --platform linux/amd64 -f Model-Development/chatbot/Dockerfile \
  --build-arg DATASET=vigil_md_prod --build-arg MODEL=published -t $IMG --push .
```

Wait until the push ends with `pushing manifest … done` before deploying.

**Deploy** (a new revision; earlier revisions stay available):

```bash
gcloud run deploy vigil-md --image $IMG --region us-central1 --project vigil-md-1792696816 \
  --service-account vigil-md-chatbot@vigil-md-1792696816.iam.gserviceaccount.com \
  --min-instances 0 --max-instances 2 \
  --memory 2Gi --cpu 1 --cpu-boost --concurrency 20 --timeout 60 \
  --scaling-cpu-target 0.5 \
  --set-env-vars VIGIL_BQ_DATASET=vigil_md_prod,VIGIL_MAX_GB_PER_QUESTION=0.25,VIGIL_RECORDS_RATE_LIMIT_PER_MINUTE=1,VIGIL_EXPORT_RATE_LIMIT_PER_MINUTE=3,VIGIL_USER_BUCKET=vigil-md-1792696816-users \
  --set-secrets VIGIL_JWT_SECRET=vigil-jwt-secret:latest
```

The same settings as CI's deploy: without `--set-secrets`, accounts are switched off.

**Check it:**

```bash
U=https://vigil-md-292904548224.us-central1.run.app
curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" $U/api/health   # model_version
gcloud run services proxy vigil-md --region us-central1 --project vigil-md-1792696816 --port 8091
# open http://localhost:8091 (through your login; the public URL works too)
```

On a running instance a question takes about 2–9 s. The first request after the service scales to
zero takes 25–40 s while the image and the 712 MB index load.

**Roll back:** move traffic to an earlier revision,

```bash
gcloud run services update-traffic vigil-md --to-revisions <revision>=100 \
  --region us-central1 --project vigil-md-1792696816
```

or deploy an image built from an older published version.

**Automatic deploy (CI).** The `deploy` job of `.github/workflows/chatbot-publish.yml` does the
steps above after every publish on a push to `main` (chatbot or website changes) and on a manual
run from `main`:
it downloads the router version just published, restores or rebuilds the `vigil_md_prod` index
(rebuilt at most once a week or when `device_search/` changes, about 0.2 GB), builds and pushes
`app:<commit>`, and deploys it as a new revision **with no traffic** under the tag `ci-<commit>`.
`api/deploy_check.py` then calls that revision: `/api/health` must report the published router
version, `vigil_md_prod` and a built index, and a search must find something. Only then does all
traffic move to the new revision. If anything fails, the previous revision keeps serving. The
service's access is not changed (public since 2026-11-29). The job runs once the repository variable
`GCP_DEPLOY_SA` is set; one-time setup (Owner on the project):

```bash
P=vigil-md-1792696816; SA=github-ci-deployer@$P.iam.gserviceaccount.com
gcloud iam service-accounts create github-ci-deployer --project $P --display-name "GitHub Actions chatbot deploy"
gcloud artifacts repositories add-iam-policy-binding vigil-md --project $P --location us-central1 \
  --member serviceAccount:$SA --role roles/artifactregistry.writer          # push the image
gcloud artifacts repositories add-iam-policy-binding vigil-md-models --project $P --location us-central1 \
  --member serviceAccount:$SA --role roles/artifactregistry.reader          # download the router
for R in run.developer run.invoker; do                                      # deploy, then check it
  gcloud run services add-iam-policy-binding vigil-md --region us-central1 --project $P \
    --member serviceAccount:$SA --role roles/$R
done
gcloud iam service-accounts add-iam-policy-binding vigil-md-chatbot@$P.iam.gserviceaccount.com --project $P \
  --member serviceAccount:$SA --role roles/iam.serviceAccountUser           # run revisions as the service's account
gcloud projects add-iam-policy-binding $P --member serviceAccount:$SA --role roles/bigquery.jobUser --condition=None
bq query --use_legacy_sql=false "GRANT \`roles/bigquery.dataViewer\` ON SCHEMA \`$P.vigil_md_prod\` TO \"serviceAccount:$SA\""
gcloud iam service-accounts add-iam-policy-binding $SA --project $P --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/projects/292904548224/locations/global/workloadIdentityPools/github/attribute.repository/NainicaD/Vigil-MD"
```

Then add the repository variable `GCP_DEPLOY_SA` = `github-ci-deployer@vigil-md-1792696816.iam.gserviceaccount.com`
(it uses the same `GCP_WIF_PROVIDER` as the publish step).

**Public access:** the service is public since 2026-11-29 (`allUsers` holds `roles/run.invoker`;
[`deployment/public_access.sh`](deployment/README.md) publishes and rolls back). The per-question
cap, the rate limits and the 2-instance maximum bound the cost of each visitor; the daily query
quota bounds the total. A deploy without `--allow-unauthenticated` / `--no-allow-unauthenticated`
(as above, and as CI does) keeps access as it is; `--no-allow-unauthenticated` would make it
private again. To make it private on purpose: `gcloud run services remove-iam-policy-binding
vigil-md --region us-central1 --project vigil-md-1792696816 --member=allUsers --role=roles/run.invoker`.

**Cost:** the service scales to zero, so idle time costs nothing; `--min-instances 1` removes the
cold start for about $10–20 a month. Images cost about $0.10 a month each. BigQuery reads per
question are the main cost.

**Remove the deployment:**

```bash
gcloud run services delete vigil-md --region us-central1 --project vigil-md-1792696816
gcloud artifacts repositories delete vigil-md --location us-central1 --project vigil-md-1792696816
gcloud projects remove-iam-policy-binding vigil-md-1792696816 \
  --member=serviceAccount:vigil-md-chatbot@vigil-md-1792696816.iam.gserviceaccount.com --role=roles/bigquery.jobUser
# remove the account's READER entry on vigil_md_prod (console: dataset > Sharing > Permissions), then:
gcloud iam service-accounts delete vigil-md-chatbot@vigil-md-1792696816.iam.gserviceaccount.com --project vigil-md-1792696816
```

The container runs anywhere Docker does; give it credentials for the same read-only account as a
secret, never in git or the image.

## Development dataset (`vigil_md_dev`)

A small copy of `vigil_md_prod` with the same tables and layout, for development and the
integration tests. Built by [`scripts/build_dev_extract.py`](scripts/build_dev_extract.py) from
[`data/dev_extract.json`](data/dev_extract.json): product codes LZG (insulin pump), BZD (CPAP),
OZD (heart pump), FTR (breast implant) and PKU (app), MAUDE reports from 2023-01-01; about 550 MB.

| Table | Rows |
|---|---|
| `maude` | 459,482 |
| `maude_problems` | 1,148,678 |
| `maude_text` | 515,147 |
| `recall` / `enforcement` | 273 / 139 |
| `gudid` | 8,155 |
| `entity_reports` / `entity_catalog` | 1,041,954 / 1,063 |

```bash
python scripts/build_dev_extract.py --estimate-only    # dry runs (free)
python scripts/build_dev_extract.py --yes              # rebuild the extract (about 12.8 GB read once)
python ../../Data-Pipeline/scripts/warehouse/build_summaries.py --project vigil-md-1792696816 \
       --dataset vigil_md_dev --max-gb 1               # its summary tables (about 0.24 GB)
python -m device_search.build_index --no-pma           # its search index (no PMAs)
```

The extract script writes only to a `vigil_md_dev*` dataset. To change what is copied, edit
`dev_extract.json`, bump `version`, and rebuild the extract, its summaries and its index.

## Tests

```bash
pytest -q                     # unit tests: fake router, index and BigQuery; no network, no cost
pytest -m integration -q      # on vigil_md_dev: query layer, search and answers vs independent SQL
```

Unit tests log to a temporary MLflow store. CI runs the unit tests, retrains the router and runs
the gate on every pull request; integration tests run on request only.
