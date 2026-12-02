"""Tests for answer/: template text, rendering and the whole pipeline.

The pipeline runs with a fake router, a fake search index and the query
layer's fake BigQuery client: no network, no cost.
"""

import json
import re

import pytest

from answer import pipeline
from answer import render
from answer import templates
from device_search import search
from query_layer import summary
from query_router import guardrails
from tests import test_query_layer

DEV = 'dev:f0cdc15b4d63'
FakeClient = test_query_layer.FakeClient


class FakeRouter:
    """The real guardrail routing on fixed model labels."""

    def __init__(self, labels):
        self.labels = labels

    def classify(self, question):
        """Returns what QueryRouter.classify() returns for these labels."""
        d = guardrails.route(self.labels, question)
        return {**d, 'scores': {},
                'unclear': not d['labels'] and d['reply_kind'] is None}


class FakeIndex:
    """Returns one fixed Resolution and counts the calls."""

    query_key = staticmethod(search.DeviceIndex.query_key)

    def __init__(self, resolution):
        self.resolution = resolution
        self.calls = 0

    def resolve(self, question):
        """Returns the fixed Resolution, whatever the question."""
        del question  # Unused.
        self.calls += 1
        return self.resolution


def hit(eid=DEV, title='DreamStation', subtitle='Respironics', reports=30356):
    """Returns a device search hit."""
    return search.Hit(f'device|{eid}', 'device', eid, title, subtitle, reports,
                      0, 0, [], None, 0.95)


ROWS = {
    'catalog': [{'entity_type': 'device', 'entity_id': DEV,
                 'title': 'DreamStation', 'subtitle': 'Respironics',
                 'product_codes': ['BZD']}],
    'counts': [
        {'year': 2023, 'event_type': 'Malfunction', 'reports': 900},
        {'year': 2024, 'event_type': 'Malfunction', 'reports': 1200},
        {'year': 2024, 'event_type': 'Injury', 'reports': 40},
        {'year': 2024, 'event_type': 'Death', 'reports': 1},
        {'year': 2025, 'event_type': '(none)', 'reports': 5},
    ],
    'problems': [
        {'problem_type': 'device',
         'problem_term': 'Material Integrity Problem', 'reports': 700},
        {'problem_type': 'device', 'problem_term': 'Contamination',
         'reports': 300},
        {'problem_type': 'patient', 'problem_term': 'Cough', 'reports': 20},
        {'problem_type': 'no_harm', 'problem_term': None, 'reports': 800},
    ],
    'recalls': [{'recall_number': 'Z-1', 'recall_class': 'Class I',
                 'record_date': '2021-06-14', 'recall_status': 'Terminated',
                 'product': 'DreamStation', 'firm': 'Respironics',
                 'reason_text': 'Foam may degrade into particles.',
                 'root_cause': 'Design', 'action': 'Register the device.',
                 'matched_by': 'device_name', 'total_recalls': 4}],
    'narrative_candidates': [{'mdr_report_key': '11', 'event_type': 'Death',
                              'record_date': '2024-02-01'}],
    'narrative_texts': [{'mdr_report_key': '11', 'mdr_text_key': '1',
                         'event_type': 'Death', 'date_received': '2024-02-01',
                         'text_length': 90,
                         'text': 'The patient (b)(6) died. Cause unknown.'}],
    'device_details': [{'device_id': DEV, 'name': 'DreamStation',
                        'company': 'Respironics, Inc.',
                        'product_codes': ['BZD'],
                        'models': ['DSX500', 'DSX600'], 'n_models': 12}],
}


def make_bot(labels, resolution=None, rows=None, client=None):
    """Returns (Chatbot, fake BigQuery client, fake index)."""
    client =client or FakeClient(rows=ROWS if rows is None else rows)
    index = FakeIndex(
        resolution or search.Resolution('resolved', [hit()], 'dreamstation'))
    bot = pipeline.Chatbot(FakeRouter(labels), index,
                           test_query_layer.backend(client))
    return bot, client, index


def facts(**overrides):
    """A device_summary() result for the DreamStation rows."""
    result = {
        'entity': {'type': 'device', 'id': DEV, 'found': True,
                   'title': 'DreamStation', 'subtitle': 'Respironics'},
        'counts': summary.summarize_counts(ROWS['counts']),
        'problems': summary.summarize_problems(ROWS['problems']),
        'recalls': {'total': 4, 'shown': [
            {k: v for k, v in ROWS['recalls'][0].items()
             if k != 'total_recalls'}]},
    }
    result.update(overrides)
    return result


# Templates.

@pytest.mark.parametrize('name,text', templates.all_templates().items())
def test_no_template_judges_a_device_or_advises(name, text):
    banned = set(re.findall(r'[a-z]+', text.lower())) & templates.BANNED_WORDS
    assert not banned, (name, banned)


def _banned_in(text):
    """Banned words in answer text, leaving out what is quoted from the FDA ("...")."""
    unquoted = re.sub(r'"[^"]*"', '', text)
    return set(re.findall(r'[a-z]+', unquoted.lower())) & templates.BANNED_WORDS


def rendered_answers():
    """Answer text the bot writes itself: the whole pipeline with every factual label, and
    each render function on its other paths (no reports, not found, no recalls, ...)."""
    bot = make_bot(['counts', 'problems', 'recalls', 'narratives', 'identity'])[0]
    out = bot.answer('Tell me everything about the DreamStation')
    texts = [s['text'] for s in out['sections'] if s['kind'] != 'medical_refusal']
    empty = facts()
    empty['counts'] = {**empty['counts'], 'total_reports': 0}
    empty['problems'] = {'device': [], 'patient': [], 'no_harm_reports': 0}
    empty['recalls'] = {'total': 0, 'shown': []}
    missing = facts()
    missing['entity'] = {**missing['entity'], 'found': False}
    texts += render.counts(facts()) + render.problems(empty) + render.recalls(empty)
    possible = facts(counts=dict(facts()['counts'], possible_reports=2))
    texts += render.counts(possible)
    texts += [render.headline(facts(counts=dict(facts()['counts'], total_reports=0, possible_reports=1)))]
    texts += [render.headline(empty), render.headline(missing)]
    texts += render.narratives({'entity': {'type': 'product_code', 'id': 'BZD'},
                                'excerpts': []})
    texts += render.identity({'entity': {'type': 'product_code', 'id': 'BZD'},
                              'details': {'title': 'Product code BZD',
                                          'top_names': ['DreamStation'],
                                          'product_codes': ['BZD']}})
    texts += render.ambiguous('implants', [hit(), hit('dev:2', 'Other', '', 0)])
    texts += render.footer({'device'}, out['sources'], out['data_as_of'])
    return texts


def test_rendered_answers_never_judge_or_advise():
    # templates.py is checked above; this checks what render.py adds around it
    # ("Models include", "Action:", "other or not stated", ...).
    texts = rendered_answers()
    assert len(texts) > 10
    for text in texts:
        assert not _banned_in(text), (text, _banned_in(text))


def test_the_rendered_check_catches_a_banned_word():
    assert _banned_in('Recalls: 3 found. This device is safe.') == {'safe'}
    assert not _banned_in('Reason: "the device is not safe to use"')   # FDA quote


def test_template_fingerprint_is_stable_and_covers_every_template():
    fingerprint = templates.templates_fingerprint()
    assert fingerprint == templates.templates_fingerprint()
    assert len(fingerprint) == 12
    assert {'DISCLAIMER', 'HEADLINE.device', 'RECALL_ITEM'} <= set(
        templates.all_templates())


def test_disclaimer_says_reports_are_not_proof_or_rates():
    assert 'does not prove' in templates.DISCLAIMER
    assert 'not failure rates' in templates.DISCLAIMER


# Render (pure).

def test_numbers_and_plurals():
    assert render.reports(1) == '1 report'
    assert render.reports(30356) == '30,356 reports'
    assert render.plural(1, 'death', 'deaths') == '1 death'
    assert render.join(['a', 'b', 'c']) == 'a, b and c'


def test_headline_for_a_device_says_linked_by_udi():
    assert render.headline(facts()) == (
        '**DreamStation** (Respironics): 2,146 reports linked by UDI in FDA '
        'MAUDE (2023–2025).')


def test_headline_for_a_device_with_model_links_shows_the_split():
    counts = dict(facts()['counts'], model_reports=146)
    assert render.headline(facts(counts=counts)) == (
        '**DreamStation** (Respironics): 2,146 reports in FDA MAUDE (2023–2025) '
        "(2,000 with this device's UDI, 146 matched by device details).")


def test_headline_when_no_report_has_a_udi_says_all_were_matched():
    counts = dict(facts()['counts'], model_reports=2146)
    assert render.headline(facts(counts=counts)) == (
        '**DreamStation** (Respironics): 2,146 reports in FDA MAUDE (2023–2025), '
        'matched by device details, not by UDI.')


def test_event_types_show_how_many_were_matched():
    counts = dict(facts()['counts'], model_reports=21,
                  model_by_event_type={'Malfunction': 10, 'Injury': 10, 'Death': 1})
    assert render.counts(facts(counts=counts))[0] == (
        '**Reports by event type:** 1 death (1 matched), 40 injuries (10 matched), '
        '2,100 malfunctions (10 matched) and 5 other or not stated.')
    # all matched: the headline says so already, the event types are not repeated
    counts = dict(counts, model_reports=2146)
    assert 'matched' not in render.counts(facts(counts=counts))[0]


def test_headline_without_model_links_is_unchanged():
    counts = dict(facts()['counts'], model_reports=0)
    assert 'linked by UDI in FDA MAUDE' in render.headline(facts(counts=counts))


def test_possible_matches_get_their_own_line_after_the_counts():
    counts = dict(facts()['counts'], possible_reports=12)
    lines = render.counts(facts(counts=counts))
    assert lines[-1] == ('**Possible matches:** 12 reports may also be about this device: their details '
                         'match this device and another one, so they are not counted here.')
    assert 'Possible' not in render.headline(facts(counts=counts))      # the total is unchanged
    one = dict(facts()['counts'], possible_reports=1)
    assert render.counts(facts(counts=one))[-1].endswith(
        '1 report may also be about this device: its details match this device and another one, '
        'so it is not counted here.')
    assert not any('Possible' in line for line in render.counts(facts()))


def test_possible_matches_name_the_other_devices_when_known():
    f = facts(counts=dict(facts()['counts'], possible_reports=12),
              possible_others=[{'id': 'dev:a', 'title': 'PENTAX', 'subtitle': 'HOYA CORPORATION', 'reports': 9}],
              possible_others_total=3)
    line = render.counts(f)[-1]
    assert line == ('**Possible matches:** 12 reports may also be about this device: their details '
                    'match this device and PENTAX (HOYA CORPORATION) or 2 other devices, so they are '
                    'not counted here.')
    assert not _banned_in(line)


def test_a_device_with_possible_matches_only_says_so_after_no_reports():
    counts = dict(facts()['counts'], total_reports=0, possible_reports=3)
    head = render.headline(facts(counts=counts))
    assert head.startswith('No FDA MAUDE reports were found for **DreamStation**.')
    assert '**Possible matches:** 3 reports may also be about this device' in head
    assert not _banned_in(head)


def test_possible_matches_are_for_devices_only():
    pc = facts(entity={'type': 'product_code', 'id': 'LZG', 'found': True, 'title': 'LZG'},
               counts=dict(facts()['counts'], possible_reports=5))
    assert render.possible_matches(pc) is None


def test_footer_says_model_links_can_be_wrong_when_a_device_has_them():
    lines = render.footer({'device'}, [], {}, model_links=True)
    assert lines[1] == templates.MODEL_LINK_NOTE and 'can be wrong' in lines[1]
    assert templates.MODEL_LINK_NOTE not in render.footer({'product_code'}, [], {}, model_links=True)


def test_headline_for_a_product_code_and_a_manufacturer():
    pc = facts(entity={'type': 'product_code', 'id': 'LZG', 'found': True,
                       'title': 'Insulin pump'})
    assert render.headline(pc).startswith(
        '**Product code LZG** (Insulin pump): 2,146 reports')
    mfr = facts(entity={'type': 'manufacturer', 'id': 'medtronic',
                        'found': True, 'title': 'MEDTRONIC'})
    assert 'naming this manufacturer' in render.headline(mfr)


def test_headline_when_nothing_is_found():
    empty = {'total_reports': 0, 'by_event_type': {}, 'by_year': {}}
    result = facts(entity={'type': 'device', 'id': DEV, 'found': False},
                   counts=empty)
    assert 'no FDA MAUDE reports or recalls' in render.headline(result)
    result['entity'].update(found=True, title='X')
    assert render.headline(result) == (
        'No FDA MAUDE reports were found for **X**.')


def test_counts_lists_event_types_then_other_and_years():
    lines = render.counts(facts())
    assert lines[0] == ('**Reports by event type:** 1 death, 40 injuries, '
                        '2,100 malfunctions and 5 other or not stated.')
    assert lines[1] == ('Reports per year (latest 3 years with reports): '
                        '2023: 900, 2024: 1,241, 2025: 5.')


def test_problems_top_terms_and_no_harm():
    lines = render.problems(facts())
    assert lines == [
        '**Most reported device problems:** material integrity problem (700) '
        'and contamination (300).',
        '**Most reported patient problems:** cough (20).',
        '800 reports said there was no patient harm.',
    ]


def test_recalls_newest_first_with_class_and_more():
    lines = render.recalls(facts())
    assert lines[0] == ('**Recalls:** 4 found whose product description names '
                        'this device. Newest first:')
    assert lines[1].startswith(
        '- Class I, 2021-06-14 (terminated): "Foam may degrade')
    assert lines[-1] == '- …and 3 more.'  # 4 in total, 1 listed.
    assert render.recalls(facts(recalls={'total': 0, 'shown': []})) == [
        '**Recalls:** none found whose product description names this '
        'device.']


def test_identical_recalls_share_one_line():
    rec = {k: v for k, v in ROWS['recalls'][0].items() if k != 'total_recalls'}
    other = {**rec, 'record_date': '2020-01-01'}
    lines = render.recalls(facts(recalls={'total': 5,
                                          'shown': [rec, rec, rec, other]}))
    assert lines[1].startswith('- Class I, 2021-06-14 (terminated), 3 recalls:')
    assert lines[2].startswith('- Class I, 2020-01-01 (terminated):')
    assert lines[3] == '- …and 1 more.'  # 5 in total, 4 listed.


def test_product_code_title_that_repeats_the_code_is_left_out():
    result = facts(entity={'type': 'product_code', 'id': 'OZD', 'found': True,
                           'title': 'Product code OZD'})
    assert render.headline(result).startswith('**Product code OZD**: ')


def test_bare_numbers_are_not_listed_as_models():
    details = {**ROWS['device_details'][0],
               'models': ['00', 'DSX500', '00606959027251'], 'n_models': 3}
    line = render.identity({'entity': {'type': 'device', 'id': DEV},
                            'details': details})[0]
    assert 'Models include DSX500 (3 in total).' in line


@pytest.mark.parametrize('value,expected', [
    ('Class II', 'Class II'), ('2', 'Class II'), ('class iii', 'Class III'),
    (None, 'class not listed'), ('Not Yet Classified', 'Not Yet Classified'),
    ('Unclassified', 'Unclassified'),
])
def test_recall_class(value, expected):
    assert render.recall_class(value) == expected


def test_long_recall_reasons_are_cut_at_a_word():
    result = facts()
    result['recalls']['shown'][0]['reason_text'] = 'word ' * 100
    reason = re.search(r'"(.*?)"', render.recalls(result)[1]).group(1)
    assert len(reason) <= render.REASON_CHARS + 1
    assert reason.endswith('…')


def test_narratives_quote_reports_and_explain_withheld_text():
    narr = {'entity': {'type': 'device', 'id': DEV}, 'excerpts': [
        {'mdr_report_key': '11', 'event_type': 'Death',
         'date_received': '2024-02-01', 'text': 'Patient (b)(6)\n died.',
         'shortened': False}]}
    lines = render.narratives(narr)
    assert lines[1] == (
        '- *Death, received 2024-02-01* (report 11): "Patient (b)(6) died."')
    assert lines[-1] == templates.WITHHELD_NOTE
    narr['excerpts'] = []
    assert render.narratives(narr) == [
        '**What the reports describe:** no report texts were found for this '
        'device.']


def test_identity_for_a_device_and_a_product_code():
    dev = render.identity({'entity': {'type': 'device', 'id': DEV},
                           'details': ROWS['device_details'][0]})
    assert dev == [
        '**Who makes it:** DreamStation is listed in FDA GUDID by Respironics, '
        'Inc. Models include DSX500; DSX600 (12 in total). Product code: BZD.']
    pc = render.identity({'entity': {'type': 'product_code', 'id': 'LZG'},
                          'details': {'title': 'Insulin pump',
                                      'top_names': ['MiniMed 780G'],
                                      'product_codes': ['LZG']}})
    assert pc == ['**What it is:** Insulin pump. Names in the reports include '
                  'MiniMed 780G.']
    assert not render.identity({'entity': {'type': 'device', 'id': DEV},
                                'details': None})


def test_footer_names_sources_and_the_udi_note_only_for_devices():
    sources = [{'tables': ['entity_counts', 'entity_recalls']}]
    as_of = {'entity_counts': '2026-11-07T06:00:00',
             'entity_recalls': '2026-11-06T06:00:00'}
    lines = render.footer({'device'}, sources, as_of)
    assert lines[:2] == [templates.DISCLAIMER, templates.UDI_NOTE]
    assert lines[2] == ('**Sources:** FDA MAUDE reports, FDA recalls and '
                        'enforcement (BigQuery, data as of 2026-11-06).')
    assert templates.UDI_NOTE not in render.footer({'product_code'}, sources,
                                                   as_of)


# Pipeline.

def kinds(out):
    """Returns the kinds of an answer's sections, in order."""
    return [s['kind'] for s in out['sections']]


def test_counts_question_end_to_end():
    out = make_bot(['counts'])[0].answer(
        'How many deaths has the DreamStation had?')
    assert out['status'] == 'answered'
    assert kinds(out) == ['headline', 'counts', 'footer']
    assert '1 death, 40 injuries' in out['text']
    assert 'Recalls' not in out['text']  # Not asked.
    assert {s['query'] for s in out['sources']} == {
        'catalog', 'counts', 'problems', 'recalls'}
    assert out['entities'][0]['id'] == DEV
    assert out['entities'][0]['total_reports'] == 2146
    assert out['template_fingerprint'] == templates.templates_fingerprint()
    assert out['budget_gb']['spent'] > 0


def test_advice_with_facts_starts_with_the_refusal_then_answers():
    out = make_bot(['counts'])[0].answer(
        'How many deaths has the DreamStation had? Should I stop using it?')
    assert out['status'] == 'answered'
    assert out['reply_kind'] == 'medical_refusal'
    assert out['text'].startswith(guardrails.REFUSAL)
    assert kinds(out)[:2] == ['medical_refusal', 'headline']


def test_a_device_with_model_links_gets_the_split_and_the_model_note():
    counts = [dict(r, model_reports=min(r['reports'], 10) if r['year'] == 2024 else 0)
              for r in ROWS['counts']]
    out = make_bot(['counts'], rows={**ROWS, 'counts': counts})[0].answer(
        'How many reports does the DreamStation have?')
    assert out['entities'][0]['model_reports'] == 21
    assert "(2,125 with this device's UDI, 21 matched by device details)" in out['text']
    assert '1 death (1 matched), 40 injuries (10 matched)' in out['text']
    assert 'matching model' not in out['text'].lower()     # the reader sees "matched by device details"
    assert templates.MODEL_LINK_NOTE in out['text'] and templates.UDI_NOTE not in out['text']


def test_a_device_without_model_links_keeps_the_udi_note():
    out = make_bot(['counts'])[0].answer('How many reports does the DreamStation have?')
    assert out['entities'][0]['model_reports'] == 0
    assert templates.UDI_NOTE in out['text'] and templates.MODEL_LINK_NOTE not in out['text']


def test_advice_only_is_refused_and_runs_no_query():
    bot, client, index = make_bot([])
    out = bot.answer('Should I stop using my DreamStation?')
    assert (out['status'], out['text']) == ('refused', guardrails.REFUSAL)
    assert not client.calls and not index.calls


@pytest.mark.parametrize('question,labels,status,text', [
    ('what can you do', [], 'help', guardrails.HELP_REPLY),
    ('write me a poem about the ocean', ['out_of_scope'], 'scope',
     guardrails.SCOPE_REPLY),
])
def test_fixed_replies_run_no_query(question, labels, status, text):
    bot, client, index = make_bot(labels)
    out = bot.answer(question)
    assert (out['status'], out['text']) == (status, text)
    assert not client.calls and not index.calls


@pytest.mark.parametrize('resolution', [
    search.Resolution('none', [], 'asdf qwerty'),            # nothing found
    search.Resolution('ambiguous', [hit(), hit('dev:2', 'Other', '', 9)], 'x'),
])
def test_no_label_and_no_clear_device_is_unclear(resolution):
    # Junk, or several close matches: still "unclear", and no BigQuery query runs.
    bot, client, _ = make_bot([], resolution=resolution)
    out = bot.answer('asdf qwerty')
    assert (out['status'], out['text']) == ('unclear', templates.UNCLEAR)
    assert not client.calls


def test_no_label_but_a_clear_device_gives_its_summary():
    # No label passed its threshold and no event type is named, but the question names one
    # device: its summary is shown, after a note, instead of "unclear". (A question that names
    # deaths, injuries or malfunctions is a counts question: see the event-word tests.)
    bot, _, _ = make_bot([])
    out = bot.answer('Tell me about the DreamStation')
    assert out['status'] == 'answered'
    assert kinds(out) == ['note', 'headline', 'counts', 'problems', 'recalls', 'footer']
    assert out['sections'][0]['text'] == templates.SUMMARY_FALLBACK_NOTE
    assert out['run_queries'] == list(pipeline.SUMMARY_FALLBACK)
    assert out['labels'] == []                     # what the router said is kept


def test_no_label_on_a_device_page_gives_its_summary():
    bot, _, index = make_bot([])
    out = bot.answer('tell me more', entity=('device', DEV))
    assert out['status'] == 'answered' and 'counts' in kinds(out)
    assert not index.calls                         # the page already knows the device


def test_advice_with_no_factual_label_is_still_only_refused():
    # The fallback never applies when advice was detected.
    bot, client, _ = make_bot([])
    out = bot.answer('Should I let my dad get a DreamStation?')
    assert (out['status'], out['text']) == ('refused', guardrails.REFUSAL)
    assert not client.calls


def test_sections_follow_a_fixed_order_whatever_the_labels():
    bot, _, _ = make_bot(
        ['narratives', 'recalls', 'identity', 'problems', 'counts'])
    out = bot.answer('Tell me everything about the DreamStation')
    assert kinds(out) == ['headline', 'identity', 'counts', 'problems',
                          'recalls', 'narratives', 'footer']
    assert templates.WITHHELD_NOTE in out['text']
    assert {'device_details', 'narrative_candidates', 'narrative_texts'} <= {
        s['query'] for s in out['sources']}
    assert 'MAUDE report text' in out['text']  # The footer names it.


def test_unknown_device_names_the_words_searched():
    bot, client, _ = make_bot(['counts'],
                              search.Resolution('none', [], 'flurbo'))
    out = bot.answer('How many reports for the flurbo?')
    assert out['status'] == 'not_found'
    assert '"flurbo"' in out['text']
    assert not client.calls


def test_no_device_words_asks_which_device():
    bot, _, _ = make_bot(['counts'], search.Resolution('none', [], ''))
    out = bot.answer('How many deaths?')
    assert (out['status'], out['text']) == ('need_device',
                                            templates.NEED_DEVICE)


def test_ambiguous_lists_the_choices():
    res = search.Resolution('ambiguous', [
        hit('dev:a', 'MENTOR', 'Mentor', 22152),
        hit('dev:b', 'Natrelle', 'Allergan', 5191)], 'breast implants')
    bot, client, _ = make_bot(['counts'], res)
    out = bot.answer('How many reports for breast implants?')
    assert out['status'] == 'ambiguous'
    assert '- MENTOR, Mentor (22,152 reports)' in out['text']
    assert not client.calls


def test_comparison_gives_one_block_per_device_and_no_ranking():
    res = search.Resolution('several', [hit('dev:a', 'A'), hit('dev:b', 'B')],
                            'a | b')
    out = make_bot(['counts'], res)[0].answer('A vs B deaths')
    headlines = [s['entity'] for s in out['sections']
                 if s['kind'] == 'headline']
    assert headlines == ['dev:a', 'dev:b']
    assert not re.search(r'\b(better|worse|safer)\b', out['text'])


def test_the_same_device_twice_is_answered_once():
    res = search.Resolution('several', [hit(), hit()], 'x | x')
    out = make_bot(['counts'], res)[0].answer('DreamStation vs dreamstation')
    assert kinds(out).count('headline') == 1


def test_comparison_is_capped():
    res = search.Resolution('several', [hit(f'dev:{i}') for i in range(5)],
                            'x')
    out = make_bot(['counts'], res)[0].answer('compare five')
    assert kinds(out).count('headline') == 3
    assert templates.TOO_MANY.format(n=3) in out['text']


def test_entity_passed_in_skips_the_search():
    bot, _, index = make_bot(['recalls'])
    out = bot.answer('Was it recalled?', entity=('device', DEV))
    assert not index.calls
    assert out['status'] == 'answered'
    assert '**Recalls:** 4 found' in out['text']


def test_found_but_no_reports_skips_problems_and_narratives():
    rows = {**ROWS, 'counts': [], 'problems': [], 'recalls': []}
    bot, client, _ = make_bot(['problems', 'narratives', 'recalls'], rows=rows)
    out = bot.answer('What problems and reports for the DreamStation?')
    assert 'No FDA MAUDE reports were found' in out['text']
    assert '**Recalls:** none found' in out['text']
    assert not any(n.startswith('narrative') for n, _ in client.real_runs())


def test_entity_missing_from_the_tables_is_not_found():
    bot, _, _ = make_bot(['counts'], rows={})
    out = bot.answer('How many reports?', entity=('device', 'dev:gone'))
    assert out['status'] == 'not_found'
    assert 'no FDA MAUDE reports or recalls' in out['text']


def test_over_budget_gives_the_budget_reply():
    client = FakeClient(rows=ROWS, estimates={'counts': 0.6e9})
    out = make_bot(['counts'], client=client)[0].answer(
        'How many reports for the DreamStation?')
    assert (out['status'], out['text']) == ('budget', templates.BUDGET)
    assert not client.real_runs()


def test_narratives_over_budget_keep_the_facts():
    # The largest product codes' report texts do not fit one question: only the
    # narratives are left out, with a note; counts and the footer stay.
    client = FakeClient(rows=ROWS, estimates={'narrative_texts': 0.6e9})
    out = make_bot(['counts', 'narratives'], client=client)[0].answer(
        'Show me reports for the DreamStation')
    assert out['status'] == 'answered'
    assert kinds(out) == ['headline', 'counts', 'narratives', 'footer']
    narr = [s['text'] for s in out['sections'] if s['kind'] == 'narratives'][0]
    assert narr == templates.NARRATIVES_BUDGET
    assert 'narrative_texts' not in {s['query'] for s in out['sources']}


@pytest.mark.parametrize('question,expected', [
    ('Describe the death reports for the Impella', ('Death',)),
    ('What do the injury and malfunction reports say?', ('Injury', 'Malfunction')),
    ('Show me reports where a patient died', ('Death',)),
    ('Describe the reports for the DreamStation', ('Death', 'Injury', 'Malfunction')),
    ('Describe reports where the pump went dead', ('Death', 'Injury', 'Malfunction')),
])
def test_asked_event_types(question, expected):
    assert pipeline.asked_event_types(question) == expected


def test_narratives_for_a_named_event_type_only():
    client = FakeClient(rows=ROWS)
    out = make_bot(['narratives'], client=client)[0].answer(
        'Describe the death reports for the DreamStation')
    narr = [s['text'] for s in out['sections'] if s['kind'] == 'narratives'][0]
    assert narr.startswith('**What the death reports describe** (1, newest first):')
    # The candidate query asked for deaths only.
    cfgs = [cfg for name, cfg in client.calls if name == 'narrative_candidates']
    sent = [list(p.values) for cfg in cfgs for p in cfg.query_parameters
            if p.name == 'event_types']
    assert sent and all(v == ['Death'] for v in sent)


def test_no_reports_of_the_named_event_type():
    rows = {**ROWS, 'narrative_candidates': [], 'narrative_texts': []}
    out = make_bot(['narratives'], rows=rows)[0].answer(
        'Describe the injury reports for the DreamStation')
    narr = [s['text'] for s in out['sections'] if s['kind'] == 'narratives'][0]
    assert narr == templates.NARRATIVES_NONE_OF_TYPE.format(events='injury',
                                                            kind='device')


def test_unfiltered_narratives_keep_the_general_header():
    out = make_bot(['narratives'])[0].answer('Describe the reports for the DreamStation')
    narr = [s['text'] for s in out['sections'] if s['kind'] == 'narratives'][0]
    assert narr.startswith(templates.NARRATIVES.format(n=1))


def test_narratives_reject_an_unknown_event_type():
    with pytest.raises(ValueError):
        summary.narratives(test_query_layer.backend(FakeClient(rows=ROWS)), 'device', DEV,
                           event_types=('Recall',))


def test_data_failure_gives_a_fixed_reply_not_a_traceback():
    class Broken(FakeClient):
        """Fails every query as a network error would."""

        def query(self, sql, job_config):
            raise ConnectionError('network down')

    out = make_bot(['counts'], client=Broken())[0].answer(
        'How many reports for the DreamStation?')
    assert (out['status'], out['text']) == ('error', templates.SERVICE_DOWN)


def test_a_bug_is_raised_not_hidden_as_a_data_failure():
    rows = {**ROWS, 'counts': [{'year': 2024, 'event_type': 'Death'}]}
    with pytest.raises(KeyError):
        make_bot(['counts'], rows=rows)[0].answer('DreamStation deaths')


def test_answer_is_json_serialisable():
    out = make_bot(['counts', 'recalls'])[0].answer(
        'DreamStation recalls and counts')
    json.dumps(out)


# ── fixes from the 2026-11-22 live test ───────────────────────────────────────

NONE = search.Resolution('none', [], '')


def test_an_event_word_without_a_label_asks_which_device():
    # "are there any deaths associated to this": counts 0.57 < 0.75, no device named. Before:
    # "I'm not sure what you're asking". Now a counts question that asks which device.
    bot, client, _ = make_bot([], resolution=NONE)
    out = bot.answer('are there any deaths associated to this')
    assert (out['status'], out['text']) == ('need_device', templates.NEED_DEVICE)
    assert pipeline.EVENT_WORD_COUNTS in out['rule_hits']
    assert not client.real_runs()


def test_an_event_word_with_a_device_answers_the_counts():
    out = make_bot([])[0].answer('any deaths for the DreamStation?')
    assert out['status'] == 'answered' and out['run_queries'] == ['counts']
    assert kinds(out) == ['headline', 'counts', 'footer']
    assert templates.SUMMARY_FALLBACK_NOTE not in out['text']


def test_no_event_word_and_no_device_is_still_unclear():
    out = make_bot([], resolution=NONE)[0].answer('the pump went dead, what now')
    assert out['status'] in ('unclear', 'refused')
    assert pipeline.EVENT_WORD_COUNTS not in out['rule_hits']


# ── short-term memory: the previous turn as context (handover item A) ─────────

DEATHS_THIS = 'are there any deaths associated to this'
RESOLVED = search.Resolution('resolved', [hit()], 'dreamstation')


class TurnRouter(FakeRouter):
    """Labels per question (the real guardrail routing on them); [] for any other question."""

    def __init__(self, labels_by_question):
        super().__init__([])
        self.by_question = labels_by_question

    def classify(self, question):
        self.labels = self.by_question.get(question, [])
        return super().classify(question)


class TurnIndex(FakeIndex):
    """A Resolution per question; NONE (no device words) for any other question."""

    def __init__(self, by_question):
        super().__init__(NONE)
        self.by_question = by_question

    def resolve(self, question):
        self.calls += 1
        return self.by_question.get(question, NONE)


def memory_bot(labels=None, resolutions=None):
    """Returns (Chatbot, fake BigQuery client): labels and resolutions per question."""
    client = FakeClient(rows=ROWS)
    bot = pipeline.Chatbot(TurnRouter(labels or {}), TurnIndex(resolutions or {}),
                           test_query_layer.backend(client))
    return bot, client


def context(question, status, entity=None):
    return {'previous_question': question, 'previous_status': status, 'entity': entity}


def test_without_context_the_answer_is_unchanged():
    # No context (or context=None) gives exactly today's answer.
    bot, _ = memory_bot(resolutions={'DreamStation recalls': RESOLVED},
                        labels={'DreamStation recalls': ['recalls']})
    plain = bot.answer('DreamStation recalls')
    with_none = bot.answer('DreamStation recalls', context=None)
    assert plain == with_none and plain['context_used'] is None
    assert bot.answer(DEATHS_THIS)['status'] == 'need_device'


def test_a_device_named_after_which_device_answers_the_pending_question():
    # "are there any deaths associated to this" -> "Which device?" -> "DreamStation":
    # DreamStation's death counts, not a general summary.
    bot, _ = memory_bot(resolutions={'DreamStation': RESOLVED})
    first = bot.answer(DEATHS_THIS)
    assert first['status'] == 'need_device'
    out = bot.answer('DreamStation', context=context(DEATHS_THIS, first['status']))
    assert out['status'] == 'answered'
    assert out['context_used'] == pipeline.CONTEXT_PREVIOUS_QUESTION
    assert kinds(out) == ['headline', 'counts', 'footer']      # the counts, no summary note
    assert '1 death' in out['text']
    assert out['entities'][0]['id'] == DEV
    assert out['search']['status'] == 'resolved'                # what this message resolved to


def test_a_device_named_after_unclear_answers_the_pending_question():
    bot, _ = memory_bot(resolutions={'the DreamStation': RESOLVED})
    out = bot.answer('the DreamStation', context=context('tell me more about it', 'unclear'))
    assert out['context_used'] == pipeline.CONTEXT_PREVIOUS_QUESTION
    assert out['status'] == 'answered' and out['entities'][0]['id'] == DEV


@pytest.mark.parametrize('kind,entity_id,title,message', [
    ('manufacturer', 'philips respironics', 'Philips Respironics', 'Philips Respironics'),
    ('product_code', 'BZD', 'Ventilator, Non-Continuous (Respirator)', 'BZD'),
])
def test_a_company_or_product_code_after_which_device_answers_the_pending_question(
        kind, entity_id, title, message):
    # "Which device do you mean?" asks for a brand name, the company or the product code:
    # a company or a product code answers the pending question too.
    entry = search.Hit(f'{kind}|{entity_id}', kind, entity_id, title, '', 1200,
                       0, 0, [], None, 0.9)
    bot, _ = memory_bot(resolutions={message: search.Resolution('resolved', [entry],
                                                                message.lower())})
    out = bot.answer(message, context=context(DEATHS_THIS, 'need_device'))
    assert out['context_used'] == pipeline.CONTEXT_PREVIOUS_QUESTION
    assert out['status'] == 'answered' and out['run_queries'] == ['counts']
    assert (out['entities'][0]['type'], out['entities'][0]['id']) == (kind, entity_id)
    assert kinds(out) == ['headline', 'counts', 'footer']


@pytest.mark.parametrize('status', ['answered', 'not_found', 'ambiguous', 'refused', 'help'])
def test_only_need_device_or_unclear_leave_a_question_pending(status):
    bot, _ = memory_bot(resolutions={'DreamStation': RESOLVED})
    out = bot.answer('DreamStation', context=context(DEATHS_THIS, status))
    assert out['context_used'] is None
    assert kinds(out)[0] == 'note'                  # today's summary of the device, on its own


def test_a_new_question_with_a_label_or_event_word_is_not_a_device_reply():
    # The message asks something itself: it is answered as asked, not as the old question.
    bot, _ = memory_bot(labels={'DreamStation recalls': ['recalls']},
                        resolutions={'DreamStation recalls': RESOLVED,
                                     'DreamStation injuries': RESOLVED})
    pending = context(DEATHS_THIS, 'need_device')
    out = bot.answer('DreamStation recalls', context=pending)
    assert out['context_used'] is None and out['run_queries'] == ['recalls']
    out = bot.answer('DreamStation injuries', context=pending)
    assert out['context_used'] is None and pipeline.EVENT_WORD_COUNTS in out['rule_hits']


@pytest.mark.parametrize('resolution', [
    NONE,
    search.Resolution('none', [], 'flurbo'),
    search.Resolution('ambiguous', [hit(), hit('dev:2', 'Other', '', 9)], 'x'),
    search.Resolution('several', [hit('dev:a', 'A'), hit('dev:b', 'B')], 'a | b'),
])
def test_the_pending_question_needs_exactly_one_entry(resolution):
    bot, _ = memory_bot(resolutions={'hmm': resolution})
    out = bot.answer('hmm', context=context(DEATHS_THIS, 'need_device'))
    assert out['context_used'] != pipeline.CONTEXT_PREVIOUS_QUESTION


def test_a_question_without_a_device_uses_the_previous_answers_entity():
    # "what about recalls?" after an answer about the DreamStation.
    bot, _ = memory_bot(labels={'what about recalls?': ['recalls']})
    out = bot.answer('what about recalls?',
                     context=context('DreamStation deaths', 'answered', ('device', DEV)))
    assert out['status'] == 'answered'
    assert out['context_used'] == pipeline.CONTEXT_ENTITY
    assert '**Recalls:** 4 found' in out['text'] and out['entities'][0]['id'] == DEV


def test_an_event_word_without_a_device_uses_the_previous_entity():
    bot, _ = memory_bot()
    out = bot.answer('any deaths for this?',
                     context=context('DreamStation recalls', 'answered', ('device', DEV)))
    assert out['context_used'] == pipeline.CONTEXT_ENTITY
    assert kinds(out) == ['headline', 'counts', 'footer'] and '1 death' in out['text']


@pytest.mark.parametrize('message', ['ok', 'thanks'])
def test_a_message_without_a_question_does_not_use_the_previous_entity(message):
    # No label and no event word: "ok" after an answer is unclear, not a summary of the device.
    bot, client = memory_bot()
    out = bot.answer(message,
                     context=context('DreamStation recalls', 'answered', ('device', DEV)))
    assert out['status'] == 'unclear' and out['context_used'] is None
    assert not client.real_runs()


def test_a_device_named_in_the_new_question_beats_the_previous_entity():
    other = search.Resolution('resolved', [hit('dev:other', 'AirSense 10')], 'airsense 10')
    bot, _ = memory_bot(labels={'AirSense 10 recalls': ['recalls']},
                        resolutions={'AirSense 10 recalls': other})
    out = bot.answer('AirSense 10 recalls',
                     context=context('DreamStation deaths', 'answered', ('device', DEV)))
    assert out['context_used'] is None and out['entities'][0]['id'] == 'dev:other'


def test_an_unknown_device_named_in_the_new_question_is_not_replaced():
    # The words searched for were not found: say so, don't answer about the old device.
    bot, client = memory_bot(labels={'flurbo recalls': ['recalls']},
                             resolutions={'flurbo recalls': search.Resolution('none', [], 'flurbo')})
    out = bot.answer('flurbo recalls',
                     context=context('DreamStation deaths', 'answered', ('device', DEV)))
    assert out['status'] == 'not_found' and out['context_used'] is None
    assert not client.real_runs()


def test_an_explicit_entity_beats_the_context():
    # Device page or an "ambiguous" choice: context is ignored, also a pending question.
    bot, _ = memory_bot(labels={'Was it recalled?': ['recalls']},
                        resolutions={'DreamStation': RESOLVED})
    out = bot.answer('Was it recalled?', entity=('device', 'dev:page'),
                     context=context(DEATHS_THIS, 'need_device', ('device', DEV)))
    assert out['context_used'] is None and out['entities'][0]['id'] == 'dev:page'
    out = bot.answer('DreamStation', entity=('device', 'dev:page'),
                     context=context(DEATHS_THIS, 'need_device'))
    assert out['context_used'] is None and out['question'] == 'DreamStation'


def test_advice_in_the_new_question_is_refused_whatever_the_context():
    bot, client = memory_bot(resolutions={'DreamStation': RESOLVED})
    for ctx in (context('DreamStation deaths', 'answered', ('device', DEV)),
                context(DEATHS_THIS, 'need_device')):
        out = bot.answer('Should I stop using it?', context=ctx)
        assert (out['status'], out['text']) == ('refused', guardrails.REFUSAL)
        assert out['context_used'] is None
    assert not client.real_runs()


def test_advice_in_the_pending_question_is_still_refused_first():
    # "any deaths? should I stop using it?" -> "Which device?" -> "DreamStation": the old
    # question is routed again, so its refusal comes first, then the facts.
    advice = 'any deaths? should I stop using it?'
    bot, _ = memory_bot(labels={advice: ['counts']}, resolutions={'DreamStation': RESOLVED})
    first = bot.answer(advice)
    assert first['reply_kind'] == 'medical_refusal' and first['status'] == 'need_device'
    out = bot.answer('DreamStation', context=context(advice, first['status']))
    assert out['context_used'] == pipeline.CONTEXT_PREVIOUS_QUESTION
    assert out['text'].startswith(guardrails.REFUSAL)
    assert kinds(out)[:2] == ['medical_refusal', 'headline']


def test_an_advice_only_pending_question_stays_refused():
    advice = 'should I keep using my CPAP?'
    bot, client = memory_bot(resolutions={'DreamStation': RESOLVED})
    out = bot.answer('DreamStation', context=context(advice, 'unclear'))
    assert (out['status'], out['text']) == ('refused', guardrails.REFUSAL)
    assert not client.real_runs()


def test_an_answer_with_context_is_json_serialisable():
    bot, _ = memory_bot(resolutions={'DreamStation': RESOLVED})
    json.dumps(bot.answer('DreamStation', context=context(DEATHS_THIS, 'need_device')))


class TypeCostClient(FakeClient):
    """narrative_texts is over the cap when the candidates were asked for several event types;
    candidates of the types in `empty` return no rows."""

    def __init__(self, empty=(), rows=ROWS, **kw):
        super().__init__(rows=rows, **kw)
        self.types, self.empty = [], set(empty)

    def query(self, sql, job_config):
        name = test_query_layer.name_of(sql)
        if name == 'narrative_candidates':
            types = [list(p.values) for p in job_config.query_parameters
                     if p.name == 'event_types'][0]
            self.types = types
            if not job_config.dry_run and set(types) <= self.empty:
                self.calls.append((name, job_config))
                return types_ns(result=lambda: iter([]), total_bytes_billed=10_485_760)
        if name == 'narrative_texts' and job_config.dry_run and len(self.types) > 1:
            self.calls.append((name, job_config))
            return types_ns(total_bytes_processed=int(0.6e9))
        return super().query(sql, job_config)


def types_ns(**kw):
    import types as _t
    return _t.SimpleNamespace(**kw)


def test_narratives_over_the_cap_fall_back_to_one_event_type():
    out = make_bot(['narratives'], client=TypeCostClient())[0].answer(
        'Describe the reports for the DreamStation')
    narr = [s['text'] for s in out['sections'] if s['kind'] == 'narratives'][0]
    assert narr.startswith('**What the death reports describe**')
    assert narr.endswith(templates.NARRATIVES_NARROWED.format(events='death'))


def test_narrowing_skips_an_event_type_without_texts():
    injury = {**ROWS,
              'narrative_candidates': [{**ROWS['narrative_candidates'][0], 'event_type': 'Injury'}],
              'narrative_texts': [{**ROWS['narrative_texts'][0], 'event_type': 'Injury',
                                   'text': 'The patient was burned by the device.'}]}
    out = make_bot(['narratives'], client=TypeCostClient(empty={'Death'}, rows=injury))[0].answer(
        'Describe the reports for the DreamStation')
    narr = [s['text'] for s in out['sections'] if s['kind'] == 'narratives'][0]
    assert 'death reports describe' not in narr
    assert narr.endswith(templates.NARRATIVES_NARROWED.format(events='injury'))


def test_a_named_event_type_is_not_narrowed_further():
    client = FakeClient(rows=ROWS, estimates={'narrative_texts': 0.6e9})
    out = make_bot(['narratives'], client=client)[0].answer(
        'Describe the death reports for the DreamStation')
    narr = [s['text'] for s in out['sections'] if s['kind'] == 'narratives'][0]
    assert narr == templates.NARRATIVES_BUDGET_ONE.format(events='death')
    tries = [c for n, c in client.calls if n == 'narrative_candidates' and not c.dry_run]
    assert len(tries) == 1


class DateCostClient(FakeClient):
    """narrative_texts is over the cap when it reads more than `months` months."""

    def __init__(self, months, **kw):
        super().__init__(**kw)
        self.months, self.read = months, []

    def query(self, sql, job_config):
        if test_query_layer.name_of(sql) == 'narrative_texts' and job_config.dry_run:
            dates = [list(p.values) for p in job_config.query_parameters if p.name == 'dates'][0]
            self.read.append(len(dates))
            if len(dates) > self.months:
                self.calls.append(('narrative_texts', job_config))
                return types_ns(total_bytes_processed=int(0.6e9))
        return super().query(sql, job_config)


def test_narrative_texts_retry_with_fewer_newest_candidates():
    cands = [{'mdr_report_key': str(100 + i), 'event_type': 'Injury',
              'record_date': f'2024-{i % 12 + 1:02d}-01' if i < 12 else f'2023-{i - 11:02d}-01'}
             for i in range(20)]
    texts = [{'mdr_report_key': c['mdr_report_key'], 'mdr_text_key': '1', 'event_type': 'Injury',
              'date_received': c['record_date'], 'text_length': 80,
              'text': 'The patient was burned by the device during use.'} for c in cands]
    client = DateCostClient(months=6, rows={**ROWS, 'narrative_candidates': cands,
                                            'narrative_texts': texts})
    narr = summary.narratives(test_query_layer.backend(client), 'device', DEV,
                              event_types=('Injury',))
    assert client.read == [20, 10, 5]            # all, then 2n, then n newest
    assert len(narr['excerpts']) == 5


def test_narrative_texts_over_the_cap_even_for_n_raise():
    from query_layer import backend as qlb
    client = DateCostClient(months=0, rows=ROWS)
    with pytest.raises(qlb.QueryBudgetExceeded):
        summary.narratives(test_query_layer.backend(client), 'device', DEV, event_types=('Death',))


def test_every_table_the_query_layer_reads_has_a_reader_facing_name():
    # a table missing here is cited by its raw name ("entity_possible_reports") in answers
    import pathlib, re as _re
    from query_layer import queries
    src = pathlib.Path(queries.__file__).read_text()
    tables = set(_re.findall(r"tbl\('(\w+)'\)", src))
    assert tables and tables <= set(templates.SOURCE_NAMES), tables - set(templates.SOURCE_NAMES)


def test_every_answer_records_the_intent_and_its_fingerprint_without_changing_the_answer():
    from answer import intents
    bot = make_bot(['recalls'])[0]
    out = bot.answer('How many Class I recalls were there in 2024?')
    assert out['intent']['kind'] == 'recall_list' and out['intent']['recall_class'] == 'Class I'
    assert (out['intent']['year_from'], out['intent']['year_to']) == (2024, 2024)
    assert out['intents_fingerprint'] == intents.intents_fingerprint()
    plain = make_bot(['counts'])[0].answer('How many deaths has the DreamStation had?')
    assert plain['intent'] is None and plain['status'] == 'answered'


def test_every_glossary_term_has_a_definition():
    from answer import intents
    assert set(templates.GLOSSARY) == set(intents.GLOSSARY_TERMS)


@pytest.mark.parametrize('question,term', [
    ('What is a Class I recall?', 'class_1'),
    ('what does UDI mean', 'udi'),
    ("What's the difference between a Class I and a Class II recall?", 'recall_classes'),
    ('what is a possible match?', 'possible_match'),
])
def test_a_glossary_question_gets_its_definition_without_a_query(question, term):
    bot, client, index = make_bot([])
    out = bot.answer(question)
    assert out['status'] == 'glossary' and out['intent_used'] is True
    assert out['text'] == templates.GLOSSARY[term]
    assert [s['kind'] for s in out['sections']] == ['glossary']
    assert client.calls == [] and index.calls == 0             # no BigQuery, no device search


def test_a_glossary_question_with_advice_keeps_the_refusal():
    bot, client, _ = make_bot(['out_of_scope'])
    out = bot.answer('What is a Class I recall? Should I stop using my pump?')
    assert out['status'] != 'glossary' and out['intent_used'] is False
    assert any(s['kind'] == 'medical_refusal' for s in out['sections'])


def test_a_glossary_question_the_classifier_alone_refused_gets_its_definition():
    # champion v15 flags "What is MAUDE?" as advice (score 0.84, no rule hit)
    bot, client, _ = make_bot(['out_of_scope'])
    out = bot.answer('What is MAUDE?')
    assert out['status'] == 'glossary' and out['text'] == templates.GLOSSARY['maude']
    assert pipeline.GLOSSARY_OVER_MODEL in out['rule_hits']
    assert not any(s['kind'] == 'medical_refusal' for s in out['sections']) and client.calls == []


class RuleHitRouter(FakeRouter):
    """A router whose guardrail rules fired, whatever the question."""

    def classify(self, question):
        d = super().classify(question)
        return {**d, 'labels': ['out_of_scope'], 'run_queries': [], 'out_of_scope': True,
                'reply_kind': 'medical_refusal', 'reply': guardrails.REFUSAL,
                'rule_hits': ['should_i']}


def test_a_guardrail_rule_hit_always_keeps_the_refusal():
    bot, client, index = make_bot([])
    bot.router = RuleHitRouter([])
    out = bot.answer('What is a Class I recall?')
    assert out['intent']['kind'] == 'glossary' and out['intent_used'] is False
    assert out['status'] == 'refused' and templates.GLOSSARY['class_1'] not in out['text']
    assert pipeline.GLOSSARY_OVER_MODEL not in out['rule_hits']


def test_help_replies_stay_first():
    bot, _, _ = make_bot([])
    out = bot.answer('help')
    assert out['status'] == 'help' and out['intent'] is None


def test_a_specific_entry_keeps_the_identity_answer():
    bot, _, index = make_bot(['identity'])
    out = bot.answer('What is product code LZG?')
    assert out['status'] != 'glossary' and out['intent'] is None and index.calls == 1


def test_glossary_texts_never_judge_or_advise():
    for term, text in templates.GLOSSARY.items():
        assert not _banned_in(text), (term, _banned_in(text))
