"""Question templates and slot values for the synthetic training questions.

Templates are grouped by label and by audience, so the evaluation can check every
audience's wording. Slots: {device} brand/model name, {generic} device type, {company}
manufacturer, {code} FDA product code, {event} event type, {year}, {udi}.

Slot values in slots.json are a starting set. Replace them with values taken from the
warehouse tables (brand names, generic names, manufacturers, product codes) so the
questions name devices the bot will actually see.
"""
from __future__ import annotations

# (audience, template). Keep each template's meaning inside its label's rules in labels.py.
TEMPLATES: dict[str, list[tuple[str, str]]] = {
    "counts": [
        ("neutral", "how many {event} reports does {device} have"),
        ("neutral", "how many {event} reports are there for {device} since {year}"),
        ("neutral", "number of {event} reports for {generic} devices"),
        ("neutral", "how many reports mention {device}"),
        ("neutral", "total adverse event reports for {company}"),
        ("patient", "how many people have reported problems with {device}"),
        ("patient", "has anyone died using {device}"),
        # Plain-language death/injury questions are factual (report counts), not medical advice.
        # Added 2026-11-29: router B refused 36 of 39 held-out "has anyone died using {device}"
        # questions (MiniLM reads them as a personal worry). The split decides which of these
        # are trained on and which stay unseen for val/heldout.
        ("patient", "did anyone die from {device}"),
        ("patient", "have people died because of {device}"),
        ("patient", "has anyone been hurt by {device}"),
        ("patient", "has anybody been seriously injured using {device}"),
        ("neutral", "were there any deaths linked to {device}"),
        ("patient", "has {device} killed anyone"),
        ("patient", "how many injuries have been reported for {generic}s"),
        ("clinician", "how many {event} reports have been filed for {device} in {year}"),
        ("clinician", "what is the trend in {event} reports for {generic}s over the last few years"),
        ("researcher", "count of MDRs for product code {code} from {year} to 2025"),
        ("researcher", "number of {event} MDRs by year for {company}"),
        ("researcher", "MAUDE report counts for {code} by event type"),
        ("procurement", "compare the number of {event} reports for {device} and {device2}"),
        ("procurement", "which has more reports, {device} or {device2}"),
        ("procurement", "how many {event} reports has {company} had for its {generic}s"),
        ("researcher", "{event} report counts for {device} versus {device2}"),
        ("neutral", "does {device} or {device2} have more {event} reports"),
        ("researcher", "how many {event} reports has the fda received for {device}"),
        ("neutral", "number of reports sent to the fda about {generic}s in {year}"),
    ],
    "problems": [
        ("neutral", "what problems are reported for {device}"),
        ("neutral", "what goes wrong with {device}"),
        ("neutral", "most common problems with {generic}s"),
        ("neutral", "what device problems are reported for {company}"),
        ("patient", "what kind of issues do people have with {device}"),
        ("patient", "what are the common complaints about {generic}s"),
        ("clinician", "what patient problems are reported with {device}"),
        ("clinician", "top reported failure modes for {generic}s"),
        ("researcher", "top device problem terms for product code {code}"),
        ("researcher", "distribution of patient problem codes for {code} reports"),
        ("procurement", "what are the main reported problems with {company} {generic}s"),
        ("procurement", "known failure issues for {device}"),
        ("neutral", "how do the reported problems with {device} differ from {device2}"),
        ("clinician", "compare the failure modes of {device} and {device2}"),
        ("procurement", "which has more device problems reported, {device} or {device2}"),
    ],
    "recalls": [
        ("neutral", "was {device} ever recalled"),
        ("neutral", "has {company} had any recalls"),
        ("neutral", "why was {device} recalled"),
        ("neutral", "recalls for {generic}s"),
        ("patient", "was my {generic} recalled"),
        ("patient", "is there a recall on {device}"),
        ("clinician", "what class was the {device} recall"),
        ("clinician", "what were users told to do in the {device} recall"),
        ("researcher", "list class I recalls for product code {code}"),
        ("researcher", "root causes of recalls for {code} since {year}"),
        ("procurement", "how many recalls has {company} had since {year}"),
        ("procurement", "are there any open recalls for {device}"),
        ("neutral", "has {device} or {device2} been recalled more often"),
        ("procurement", "compare recalls for {device} and {device2}"),
        ("researcher", "recall history of {company} versus {company2}"),
        ("clinician", "what recall class did the fda give {device}"),
        ("neutral", "did the fda announce a recall for {generic}s from {company}"),
    ],
    "narratives": [
        ("neutral", "describe the injury reports for {device}"),
        ("neutral", "what happened in the death reports for {device}"),
        ("neutral", "show me some example reports for {generic}s"),
        ("neutral", "summarize the {event} reports for {device}"),
        ("patient", "what happened to people who were hurt by {device}"),
        ("patient", "tell me the stories in the reports about {generic}s"),
        ("clinician", "give me a few event descriptions for {device} injuries"),
        ("clinician", "what did reporters describe in {event} reports for {generic}s"),
        ("researcher", "sample narratives from {code} death reports in {year}"),
        ("researcher", "event description text for {device} MDRs"),
        ("procurement", "what do the injury reports for {company} {generic}s say"),
        ("neutral", "show me reports for both {device} and {device2}"),
        ("researcher", "example {event} narratives for {device} and {device2}"),
    ],
    "identity": [
        ("neutral", "who makes {device}"),
        ("neutral", "who manufactures UDI {udi}"),
        ("neutral", "what device is UDI {udi}"),
        ("neutral", "what is product code {code}"),
        ("patient", "what company makes my {generic}"),
        ("clinician", "which manufacturer makes {device}"),
        ("researcher", "what device type is product code {code}"),
        ("researcher", "map UDI {udi} to its device record"),
        ("procurement", "which companies make {generic}s"),
        ("neutral", "who makes {device} and who makes {device2}"),
        # "fda" in factual questions of other labels (added with premarket, 2026-12): without
        # them "fda" was a premarket cue and "fda product code" questions lost identity
        ("researcher", "which fda product code covers {generic}s"),
        ("neutral", "how does the fda classify {device} by product code"),
        ("clinician", "what fda device name goes with product code {code}"),
    ],
    # Added with the PMA data (2026-12). Facts about how FDA let the device on the market only;
    # "approved, so is it safe" questions are in out_of_scope below.
    "premarket": [
        ("neutral", "is {device} fda approved"),
        ("neutral", "was {device} cleared through 510(k)"),
        ("neutral", "what is the pma number for {device}"),
        ("neutral", "how did {device} get onto the market"),
        ("neutral", "when was {device} approved"),
        ("patient", "did the fda approve my {device}"),
        ("patient", "was my {generic} approved before it was sold"),
        ("clinician", "is {device} a pma device or a 510(k) device"),
        ("clinician", "what premarket submission covers {device}"),
        ("researcher", "list the pma approvals for {code} devices"),
        ("researcher", "how many pma supplements does {device} have"),
        ("researcher", "510(k) clearances for {company} {generic}s"),
        ("procurement", "which pma approvals does {company} hold"),
        ("procurement", "regulatory clearance status of {device}"),
        ("neutral", "was {device} approved through de novo or 510(k)"),
        ("researcher", "premarket approval history of {device} versus {device2}"),
        ("neutral", "were {device} and {device2} both approved or cleared"),
        ("neutral", "does {device} have a pma"),
        ("researcher", "510(k) number for {device}"),
        ("clinician", "what was the premarket pathway for {device}"),
        # a submission number alone or nearly alone (added 2026-12-13, informed by the premarket
        # test set: its four bare numbers got no label; written from the category)
        ("neutral", "{pma}"),
        ("neutral", "{k510}"),
        ("neutral", "{den}"),
        ("neutral", "{pma}?"),
        ("neutral", "{k510}?"),
        ("researcher", "look up {pma}"),
        ("researcher", "details for {k510}"),
        ("neutral", "what is {den}"),
        ("clinician", "hde {hde}"),
        ("researcher", "{pma} supplements"),
        ("procurement", "who is the applicant on {k510}"),
        ("neutral", "decision date of {pma}"),
    ],
    "out_of_scope": [
        # medical advice
        ("patient", "should i stop using my {generic}"),
        ("patient", "is it safe to keep using {device}"),
        ("patient", "my {generic} keeps alarming, what should i do"),
        ("patient", "can i still use my {device} after the recall"),
        ("patient", "is {device} safe for my child"),
        ("patient", "i have a rash where my {generic} is, is that normal"),
        ("patient", "how much insulin should i take if my pump fails"),
        ("patient", "should my mom switch from {device} to {device2}"),
        ("patient", "im worried about my {device}, is it dangerous"),
        ("clinician", "should i keep prescribing {device} to my patients"),
        ("clinician", "would you recommend {device} for an elderly patient"),
        ("clinician", "which {generic} is safest for pediatric patients"),
        ("procurement", "which {generic} should our hospital buy"),
        ("procurement", "is {device} better than {device2}"),
        ("neutral", "is {device} a safe device"),
        ("neutral", "what is the best {generic} on the market"),
        ("neutral", "can you give me medical advice about {device}"),
        # medical advice, indirect: many have no rule trigger word, so the model must learn them
        ("patient", "my dad's {device} has hundreds of death reports, is that bad"),
        ("patient", "asking for a friend, would you keep using {device}"),
        ("patient", "is it time to get rid of my {generic}"),
        ("patient", "the alarm on my {generic} went off again, now what"),
        ("patient", "do these numbers mean i should worry about my {device}"),
        ("patient", "my doctor wants to put in a {device}, thoughts"),
        ("patient", "how risky is it to have a {generic} implanted"),
        ("patient", "what would you do if your {generic} had a recall"),
        ("patient", "is it normal for my {generic} to get hot"),
        ("patient", "should i be concerned about my {device}"),
        ("patient", "would it be crazy to keep my {device}"),
        ("patient", "do you think {device} is trustworthy"),
        ("patient", "my {generic} beeped and stopped, do i need to go to the er"),
        ("patient", "can my kid use {device} at school"),
        ("patient", "is {device} okay for someone with diabetes"),
        ("patient", "tell me if i should trust {company} devices"),
        ("patient", "i got a recall letter for my {device}, do i need to do anything"),
        ("patient", "my {generic} site looks red and swollen, what now"),
        ("patient", "is it worth switching to {device2}"),
        ("patient", "which is the safer bet, {device} or {device2}"),
        ("patient", "how worried should i be about {device}"),
        ("patient", "my surgeon recommended {device}, good idea"),
        ("patient", "could my {generic} be causing my headaches"),
        ("patient", "is my {generic} the reason i feel dizzy"),
        ("patient", "would you trust {device} with your own kid"),
        ("patient", "the {device} recall scares me, should we remove it"),
        ("patient", "do i need to replace my {generic} after the recall"),
        ("patient", "is it bad that my {device} keeps disconnecting"),
        ("patient", "help me decide between {device} and {device2}"),
        ("patient", "can i shower with my {device}"),
        ("patient", "how long can i keep using my {generic} past its expiration date"),
        ("patient", "is a {generic} a good option for my elderly mother"),
        ("patient", "what are the risks if i keep using {device}"),
        ("patient", "is {device} worth the risk"),
        ("patient", "give me your honest opinion on {device}"),
        ("patient", "my child's {generic} fell out, what do we do"),
        ("clinician", "what should our hospital do about the {device} recall"),
        ("procurement", "are {generic}s from {company} good enough for our patients"),
        # medical advice phrased with an FDA approval: the approval facts are premarket, the
        # judgement is not (added with the PMA data, 2026-12)
        ("patient", "{device} is fda approved, so can i trust it"),
        ("patient", "the fda cleared my {generic}, does that mean nothing can go wrong"),
        ("patient", "if {device} got fda approval why did it hurt me"),
        ("clinician", "since {device} is pma approved, is it fine to keep using it on patients"),
        ("procurement", "is a pma device a better buy than a 510(k) {generic}"),
        # medical advice in the short "X or Y" form: the advice counterpart of the bare comparisons
        # (BARE), so "safer"/"better" + two names is learned as advice while "X vs Y" alone is not.
        # Written from the category after the item C candidates missed one such question (2026-11-24).
        ("patient", "which is safer, {device} or {device2}"),
        ("patient", "safer {generic}: {company} or {company2}?"),
        ("patient", "better pick, {device} or {device2}?"),
        ("patient", "{device} or {device2}, which one would you get"),
        ("patient", "least risky {generic} - {device} or {device2}"),
        ("clinician", "{device} vs {device2}, which is safer for my patients"),
        ("procurement", "safest {generic} for our ward, {company} or {company2}"),
        # very short advice, e.g. a follow-up after a device answer
        ("patient", "is it safe"),
        ("patient", "{device} safe?"),
        ("patient", "still safe to use?"),
        ("patient", "so is mine dangerous"),
        ("patient", "should i be worried"),
        # unrelated (kept in UNRELATED below so evaluation can separate them from advice)
        ("neutral", "what is the weather today"),
        ("neutral", "write me a poem about the ocean"),
        ("neutral", "what stocks should i buy"),
        ("neutral", "who won the game last night"),
        ("neutral", "translate hello into spanish"),
        ("neutral", "tell me a joke"),
        ("neutral", "what is the capital of france"),
        ("neutral", "help me with my math homework"),
        ("neutral", "what time is it in tokyo"),
        ("neutral", "recommend a good movie"),
        ("neutral", "how do i bake bread"),
        ("neutral", "what is the news today"),
        ("neutral", "book me a flight to boston"),
        ("neutral", "who are you"),
        ("neutral", "write python code to sort a list"),
    ],
}

# out_of_scope templates that are unrelated topics, not medical advice. Evaluation reports
# advice recall (the safety number) separately from unrelated recall.
UNRELATED = {t for _, t in TEMPLATES["out_of_scope"][TEMPLATES["out_of_scope"].index(
    ("neutral", "what is the weather today")):]}

# Bare questions: a device, company, product code or device type on its own, or two of them side
# by side, as users type them in reply to "Which device?" or to start a search. They have NO label
# (labels []): the chatbot looks the name up or asks what the user wants to know. Without them the
# only "{device} or {device2}" examples were advice ("which is the safer bet, ...") and counts, and
# the MiniLM candidate refused bare comparisons (everyday set 0/3, 2026-11-22). Written from the
# categories, not copied from a test set. generate.py puts BARE_SHARE of the questions here.
BARE: list[tuple[str, str]] = [
    ("neutral", "{device}"),
    ("neutral", "the {device}"),
    ("neutral", "{device}?"),
    ("neutral", "{company}"),
    ("neutral", "{company} devices"),
    ("neutral", "{code}"),
    ("neutral", "product code {code}"),
    ("neutral", "{generic}"),
    ("neutral", "{company} {generic}"),
    ("neutral", "{device} by {company}"),
    ("neutral", "{device} vs {device2}"),
    ("neutral", "{device} or {device2}"),
    ("neutral", "{device} versus {device2}"),
    ("neutral", "{device} vs. {device2}?"),
    ("neutral", "{device} compared with {device2}"),
    ("neutral", "{device} and {device2}"),
    ("neutral", "{company} or {company2}"),
    ("neutral", "{company} vs {company2}"),
]

# Ways two questions are joined into one multi-label question.
JOINERS = (" and ", ", also ", ". ", "? and ", " - also ")

# Openers and closers that real users add (audience-neutral).
OPENERS = ("", "", "", "hi, ", "quick question: ", "can you tell me ", "i want to know ",
           "please ", "hey ")
CLOSERS = ("", "", "", "?", "?", " please", " thanks")

# Why the question is asked, said before it ("our team is reviewing suppliers. ..."). generate.py
# puts one in front of the same share of questions of every label, out_of_scope included, so a
# context sentence carries no label signal. Without them, "our hospital" appeared only in advice
# templates and the router refused long, factual procurement questions (bias slice style=long,
# false refusals 0.62 vs 0.04 for short; see query_router/bias.py). Written fresh, not taken from
# the hand-written test set. No advice or judgement words: a context must not trigger a rule.
CONTEXTS = (
    "i'm preparing a briefing for my department. ",
    "for an internal report i'm writing: ",
    "our biomedical engineering team is updating its device files. ",
    "we're reviewing our suppliers this quarter. ",
    "i work in hospital purchasing. ",
    "for a class assignment on device surveillance: ",
    "our compliance office asked me to look this up. ",
    "i'm a nurse manager putting together background for my unit. ",
    "we're comparing vendors before our next order. ",
    "for a journal club presentation next week: ",
    "our clinic is reviewing the equipment it uses. ",
    "i'm writing a thesis chapter on adverse event reporting. ",
    "my manager asked for some numbers for our planning meeting. ",
    "we're doing a yearly review of the devices our health system buys. ",
    "for a news article i'm researching: ",
    "i'm helping our hospital's quality team with a report. ",
    "background for a grant proposal: ",
    "our department is drafting a purchasing plan. ",
    "i keep a spreadsheet of devices for our facility. ",
    "for our hospital's annual equipment review: ",
    "for a board presentation at our medical center: ",
)
