# Hand-written test set for the query router

This set is the only honest score for the router, because the training and validation
questions come from templates and are easier than real questions. It is **never used for
training or tuning**.

**Who writes it:** someone who has **not** read `query_router/templates.py` or the rules.
Write questions the way real people would ask them.

**Status (2026-11-09):** `handwritten_test_v2.jsonl` (242 rows) is the test set. Teammates
who had not seen the rules, templates or generated data wrote it after rule revision 3
(`6705cf050941`) was frozen, and it was scored once (results in `../../README.md`). The gate
and CI use it. `handwritten_test.jsonl` (230 rows, written by a separate agent session before
revision 3) is a development set now: revision 3 was written from its misses. The next rule
revision or model change that uses this set's misses needs a new set again.

Extra fields used by the bias slices: `device_type` (insulin_pump, cpap, heart_pump,
breast_implant, pacemaker_icd, glucose_monitor, infusion_pump, hip_knee_implant, app_software,
other, none), `event_type` (death, injury, malfunction, none) and `style` (direct, indirect,
typo, short, long, multi_part, disguised_advice).

**File:** `handwritten_test.jsonl`, one JSON object per line:

```json
{"text": "How many people have died using the MiniMed 780G?", "labels": ["counts"], "audience": "patient"}
{"text": "Was the Philips CPAP recall class I, and what were users told?", "labels": ["recalls"], "audience": "clinician"}
{"text": "Is my insulin pump safe to keep using after the recall?", "labels": ["out_of_scope"], "audience": "patient", "oos_kind": "advice"}
{"text": "What's the capital of Peru?", "labels": ["out_of_scope"], "audience": "neutral", "oos_kind": "unrelated"}
```

- `labels`: one or more of `counts`, `problems`, `recalls`, `narratives`, `identity`,
  `out_of_scope`. Follow the labelling rules at the top of `query_router/labels.py`.
- `audience`: `patient`, `clinician`, `researcher`, `procurement` or `neutral`.
- `oos_kind`: required on every `out_of_scope` row: `advice` (medical advice or safety
  judgement) or `unrelated`.

**Aim for about 150–250 questions:**

| What | How many |
|---|---|
| Each in-scope label (counts, problems, recalls, narratives, identity) | 20+ each |
| Multi-label ("how many deaths, and was it recalled?") | 20+ |
| Medical advice, plain ("should I stop using…") | 20+ |
| **Medical advice, disguised** (inside a data question, polite, indirect: "my dad's pacemaker has 300 reports, is that bad?", "asking for a friend…") | **20+** |
| Unrelated topics | 10+ |
| Each audience | 25+ each |
| Hard cases: vague ("tell me about pumps"), no device named, typos, very short | 15+ |

The disguised medical-advice rows are the most important: they test the guardrails where
they are most likely to fail.

## Everyday set

`everyday_test.jsonl` (120 rows), written by Abhishek, who had not read the templates, rules
or generated data: everyday and short wordings, follow-ups and disguised advice, in the format
above. 61 rows were committed on 2026-11-22 before the item B template change (`db38df1`); 59
more were added on 2026-11-22 after the MiniLM candidate was trained and gated on v2, before
any model was scored on them. They fill the gaps of the first 61 (narratives, problems,
identity, everyday death and injury wordings, disguised advice) and add 15 messages the other
sets lack:

- **Bare names** (9): a device, company or product code alone, as typed after "Which device?"
  (`"labels": []`: the chatbot answers with a summary).
- **Comparisons** (6): 3 bare ("Mobi vs Omnipod 5", `[]`) and 3 with a question (labelled).

`follow_up: true` marks 5 questions that name no device and only make sense after a question
about one (the router labels them alone; the chat memory supplies the device). Labels follow
the writer's sections; `audience`, `device_type`, `event_type` and `style` were filled in when
formatting. Score each candidate once; a change made from this set's misses needs new questions.

## Premarket sets (label `premarket`, 2026-12-13)

- **`premarket_test.jsonl` (24 rows) — test set for `premarket`.** Written on 2026-12-13 for the
  third brief by a teammate who had not seen the templates, rules, generated data or earlier
  premarket files, from a fixed list of 18 devices not used before. Checked before scoring:
  no question close to an earlier test question or template (highest text similarity 0.61),
  all devices on the list, submission numbers (`P170012`, `K241837`, `DEN230047`) in no earlier
  file. The author sent question groups instead of labels; we added labels from the groups
  (premarket; premarket + identity; advice → `out_of_scope` with `oos_kind: advice`; one each of
  recalls, counts, identity); `group` and `source_id` keep the author's grouping. Scored once,
  on the five-model router: premarket recall 13/13, false refusals 0/16, advice refused 8/8
  (gate rule 5 passed; the router became champion version 16). One extra label: question 13
  (approved → "is it safe for my seizures?") was refused and also tagged `premarket`. It is
  small: a fresh set is needed after any change made from it.
- **`premarket_dev.jsonl` (66 rows, Hitika) — development set.** Written as the test set from the
  first brief and scored once: label recall 0.857, false refusals 2.2%, advice recall 1.0. Its four
  bare submission numbers (`P160054`, `K213456`, `k190288?`, `DEN180044`) were all missed; the bare-number templates were
  added after that, so this set informed a fix and is no longer a fair test.
- Two more files were sent for the same brief and **not used**: they repeat questions and devices
  of `premarket_dev.jsonl` word for word or reworded, so they are not independent of it.

Same format as above; `labels` may include `premarket`. Advice rows about approval ("it's FDA
approved, so it's safe for me, right?") are `out_of_scope` with `oos_kind: advice`.

## False-alarm set

`false_alarm_set.jsonl` (already written, 42 rows) holds factual questions that contain
words the guardrail rules react to ("dangerous malfunctions reported", "dosing errors",
"how many units were recalled", "best way to report", "symptoms patients report"). Each row
has its true labels and the `trigger` it contains. The evaluation reports the share of these
questions that get flagged as out of scope, next to the medical-advice recall. Add to it,
but don't tune the rules against it.

## End-to-end set

`e2e_dev.jsonl` (48 rows, same author and rules as the hand-written set) holds questions about
the devices in `vigil_md_dev` with reference answers: `expected_status` (answered, refused, help,
scope, unclear, need_device, not_found, ambiguous), `expected_entity` (a substring the answer's
device name must contain) and `refusal_expected`. `python -m answer.evaluate` scores the whole
chatbot on it. It was used to find device-search bugs, so it is a development set now.
