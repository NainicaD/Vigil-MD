"""Chatbot v1, end to end, no LLM: a question in, an answer with sources out.

  bot = Chatbot.open()          # Router model, search index, BigQuery.
  bot.answer('Was the DreamStation recalled, and why?')
  # {'status': 'answered', 'text': '**DreamStation** ...', 'sections': [...],
  #  'entities': [...], 'sources': [...], ...}

Steps (README, "Handoff: building the answer"):
  1. Query router: a fixed reply (help, scope, medical refusal), the parts
     asked for, or unclear.
  2. Device search: which entity (resolved, several, ambiguous or none).
  3. Query layer, one Budget per question: device_summary always; narratives
     and identity when asked.
  4. Templates (render.py): the medical refusal first when the question also
     asked for advice (policy facts_with_refusal); disclaimer and sources last.

status: answered | refused | help | scope | unclear | need_device |
        not_found | ambiguous | budget | error | glossary | ranking | ranking_scope | recall_list |
        pma | premarket_number (a 510(k), De Novo or HDE number: its kind and FDA's page)
"""

import logging
import os
import pathlib
import re

from google.api_core import exceptions as api_exceptions
from google.auth import exceptions as auth_exceptions

from answer import compare
from answer import intents
from answer import rankings
from answer import recall_lists
from answer import suggestions
from answer import render
from answer import templates
from device_search import search
from device_search.normalize import PMA_NUMBER
from query_layer import backend as ql_backend
from query_layer import config
from query_layer import summary
from query_router import guardrails
from query_router import predict

SECTION_ORDER = ('identity', 'counts', 'problems', 'recalls', 'premarket', 'narratives')
# No label passed its threshold, no advice, but the question names one device clearly (or comes
# from a device page): its summary is shown instead of "unclear" (the design always fetches it).
SUMMARY_FALLBACK = ('counts', 'problems', 'recalls')
# Event types named in a question: narratives then show only those ("describe the death
# reports"). Counts, problems and recalls are not filtered. "dead" is left out on purpose:
# "the pump went dead" is a malfunction, not a death.
EVENT_PATTERNS = (
    ('Death', re.compile(r'\b(?:deaths?|died|fatal(?:ity|ities)?)\b', re.I)),
    ('Injury', re.compile(r'\binjur(?:y|ies|ed|ing)\b', re.I)),
    ('Malfunction', re.compile(r'\bmalfunction(?:s|ed|ing)?\b', re.I)),
)


def named_event_types(question: str) -> tuple[str, ...]:
    """Returns the event types the question names, in the fixed order; () if none."""
    return tuple(et for et, pat in EVENT_PATTERNS if pat.search(question))


def asked_event_types(question: str) -> tuple[str, ...]:
    """Returns the event types the question names, in the fixed order; all three if none."""
    return named_event_types(question) or tuple(et for et, _ in EVENT_PATTERNS)
MAX_ENTITIES = 3  # Devices compared in one answer ("X vs Y vs Z").
# A recall count that names no entry refers to the previous answer's entry only with one of
# these words ("How many of its recalls were Class I?"); without them it is FDA-wide.
REFERS_BACK = re.compile(r"\b(?:its|it|this|that|these|those|them|they|their|same)\b", re.I)
# A comparison that names no fact ("X vs Y") is answered with the summary sections' facts.
# Recorded in rule_hits.
COMPARE_SUMMARY = 'compare_summary'
# Sections a comparison's table shows instead (answer/compare.py).
COMPARE_REPLACES = frozenset({'counts', 'problems', 'recalls'})
# No label passed its threshold, but the question names deaths, injuries or malfunctions ("are
# there any deaths associated to this", counts 0.57 against 0.75): it is a counts question. With
# no device the bot then asks which device instead of "unclear". Recorded in rule_hits.
EVENT_WORD_COUNTS = 'event_word_counts'
# A glossary question ("What is MAUDE?") the classifier alone flagged as advice or out of scope
# (no guardrail rule fired): the router over-refuses some of these (5 of 19 test questions on
# champion v15, out_of_scope scores 0.53-0.85 against 0.5). The definition is shown instead.
# Recorded in rule_hits. A rule hit always keeps the refusal.
GLOSSARY_OVER_MODEL = 'glossary_over_model'
# Internal key of answer(): router scores and drift signals for api/events.py. Not public.
ROUTER_SIGNALS = 'router_signals'
# Short-term memory (one turn back, kept by the browser): what answer() used from `context`,
# in out['context_used']. None: the question was answered on its own.
CONTEXT_PREVIOUS_QUESTION = 'previous_question'   # the bot had asked which device (or not
                                                  # understood); this message named one
CONTEXT_ENTITY = 'entity'                         # no device named: the previous answer's
                                                  # entity was used
CONTEXT_USED = (CONTEXT_PREVIOUS_QUESTION, CONTEXT_ENTITY)
# Previous answers that leave a question waiting for a device.
PENDING_STATUSES = ('need_device', 'unclear')
# The router the chatbot loads. VIGIL_ROUTER_DIR points it at another model directory, e.g. a
# candidate under test (models/minilm_tfidf, which needs requirements-tf.txt); unset: the champion.
DEFAULT_MODEL_DIR = pathlib.Path(
    os.environ.get('VIGIL_ROUTER_DIR')
    or pathlib.Path(__file__).resolve().parents[1] / 'models' / 'baseline')
# BigQuery, login or network failures: the user gets SERVICE_DOWN. Anything
# else is a bug and is raised.
DATA_ERRORS = (api_exceptions.GoogleAPIError, auth_exceptions.GoogleAuthError,
               OSError)


class Chatbot:
    """Wires the router, the device index and the query layer.

    Each part is passed in, so tests use fakes and a device page can share one
    index with the website.
    """

    def __init__(self, router, index, backend, max_gb: float | None = None):
        """Initializes the chatbot.

        Args:
          router: Has classify(question) -> dict, like query_router's
            QueryRouter.
          index: Has resolve(question) and query_key(hit), like
            device_search's DeviceIndex.
          backend: A query_layer BigQueryBackend.
          max_gb: Cost cap per question; None uses the query layer's default.
        """
        self.router = router
        self.index = index
        self.backend = backend
        self.max_gb = max_gb

    @classmethod
    def open(cls, dataset: str | None = None,
             model_dir: str | pathlib.Path = DEFAULT_MODEL_DIR,
             max_gb: float | None = None, cache_size: int = 0) -> 'Chatbot':
        """Loads the router model, the search index and a BigQuery backend.

        Args:
          dataset: BigQuery dataset and index name; None uses
            VIGIL_BQ_DATASET (default vigil_md_prod).
          model_dir: The router model directory.
          max_gb: Cost cap per question.
          cache_size: BigQuery results kept until their tables change (0: no cache; the
            API sets it, evaluations leave it off so every question is measured).

        Returns:
          A ready Chatbot.
        """
        dataset = dataset or config.DATASET
        return cls(predict.QueryRouter.load(model_dir),
                   search.DeviceIndex.open(dataset),
                   ql_backend.BigQueryBackend(dataset=dataset, cache_size=cache_size), max_gb)

    def answer(self, question: str,
               entity: tuple[str, str] | None = None,
               context: dict | None = None) -> dict:
        """Answers one question.

        Args:
          question: What the user typed.
          entity: (entity_type, entity_id) to skip the device search, e.g. on
            a device page or for a follow-up question.
          context: The previous turn, kept by the browser (one turn back, never stored
            here): {'previous_question': str, 'previous_status': str,
            'entity': (entity_type, entity_id) | None}. Rules, in this order:
            1. An explicit `entity` wins; context is ignored.
            2. The new question is routed as always: help, scope and refusal replies are
               final, so context never turns a refusal into an answer.
            3. Pending question: the previous answer was need_device or unclear, the new
               message has no label and no event word, and its search resolves one entry:
               the previous question is answered about that entry (routed again, so its own
               refusal still applies). context_used = 'previous_question'.
            4. Carry-over: the new question names no device (search none, empty phrase), has
               a label or an event word, and context has an entity: that entity is used.
               context_used = 'entity'. A device named in the new question wins.
            5. Otherwise the question is answered on its own.

        Returns:
          A JSON-friendly dict: status, text, sections, labels, entities,
          sources, data_as_of, budget_gb, search, context_used and both fingerprints.
        """
        if entity:
            context = None                                  # rule 1
        route = self.router.classify(question)
        if context:
            out = self._answer_pending(question, route, context)   # rule 3
            if out is not None:
                return self._with_suggestions(out)
        carry = tuple(context['entity']) if context and context.get('entity') else None
        return self._with_suggestions(self._answer(question, route, entity, carry))

    def _with_suggestions(self, out: dict) -> dict:
        """Adds `suggestions`: up to three next questions, each checked by the router
        (answer/suggestions.py). Never fails an answer: on any error, none."""
        try:
            out['suggestions'] = suggestions.follow_ups(out, self.index, self.router)
        except Exception:                      # pylint: disable=broad-except
            logging.exception('Suggestions failed')
            out['suggestions'] = []
        return out

    def _answer_pending(self, question: str, route: dict, context: dict) -> dict | None:
        """Rule 3: the new message only names the entry the bot asked for. Returns the
        previous question's answer about it, or None if the rule does not apply."""
        previous = (context.get('previous_question') or '').strip()
        if (not previous or context.get('previous_status') not in PENDING_STATUSES
                or route['reply_kind'] is not None or route['labels']
                or named_event_types(question)):
            return None
        res = self.index.resolve(question)
        if res.status != 'resolved' or len(res.matches) != 1:
            return None
        key = self.index.query_key(res.matches[0])
        out = self._answer(previous, self.router.classify(previous),
                           (key['entity_type'], key['entity_id']), None)
        out['context_used'] = CONTEXT_PREVIOUS_QUESTION
        out['search'] = self._search_dict(res)              # what this message resolved to
        return out

    @staticmethod
    def _search_dict(res) -> dict:
        return {'status': res.status, 'phrase': res.phrase,
                'matches': [{'type': h.kind, 'id': h.entity_id,
                             'title': h.title, 'score': h.score}
                            for h in res.matches]}

    def _by_pma_number(self, question: str) -> tuple[search.Resolution | None, str | None]:
        """The site devices that cite the question's PMA numbers (P + 6 digits). (resolution,
        None) when every number has devices: one each → resolved / several; more than one for a
        number → ambiguous, the first such number's top 3 by reports (P150033 has 4).
        (None, number) when a number has no site device; (None, None) without PMA numbers or
        PMA data."""
        lookup = getattr(self.index, 'pma_record', None)
        numbers = list(dict.fromkeys(m.group(1).upper() for m in PMA_NUMBER.finditer(question.lower())
                                     if m.group(1)[0] == 'p'))
        if lookup is None or not numbers:
            return None, None
        picked = []
        for number in numbers:
            devices = [search.Hit(f"device|{d['entity_id']}", 'device', d['entity_id'], d['title'],
                                  d.get('subtitle') or '', d.get('reports') or 0, 0, 0, [], None,
                                  1.0, recalls=d.get('recalls') or 0)
                       for d in (lookup(number) or {}).get('devices', [])]
            if not devices:
                return None, number
            if len(devices) > 1:
                return search.Resolution('ambiguous', devices[:3], number), None
            picked.append(devices[0])
        return (search.Resolution('resolved' if len(picked) == 1 else 'several', picked,
                                  ' | '.join(numbers)), None)

    def _answer(self, question: str, route: dict, entity: tuple[str, str] | None,
                carry: tuple[str, str] | None) -> dict:
        """Answers one routed question; `carry` is the previous answer's entity (rule 4)."""
        intent = intents.detect(question)
        out = {'question': question, 'labels': route['labels'],
               'run_queries': route['run_queries'],
               'reply_kind': route['reply_kind'],
               'rule_hits': route.get('rule_hits', []), 'entities': [],
               'sections': [], 'sources': [], 'data_as_of': {},
               'budget_gb': None, 'search': None, 'context_used': None,
               'template_fingerprint': templates.templates_fingerprint(),
               'rules_fingerprint': guardrails.rules_fingerprint(),
               # Question types beyond the router's labels (answer/intents.py), and whether this
               # answer used it (glossary and ranking; the other kinds are recorded only for now).
               'intent': intent.as_dict() if intent else None,
               'intent_used': False,
               'ranking': None,        # a ranking answer's data (answer/rankings.py), for links
               'recall_list': None,    # a recall list's data (answer/recall_lists.py), for links
               'pma': None,            # a PMA-number answer's PMA, for the link to its page
               'intents_fingerprint': intents.intents_fingerprint(),
               # For monitoring (api/events.py); the API removes it before replying.
               ROUTER_SIGNALS: {'scores': route.get('scores') or {},
                                'unclear': route.get('unclear'),
                                'unknown_word_share': route.get('unknown_word_share')}}
        sections = out['sections']
        if route['reply']:
            sections.append({'kind': route['reply_kind'],
                             'text': route['reply']})

        def done(status: str) -> dict:
            out['status'] = status
            out['text'] = '\n\n'.join(s['text'] for s in sections)
            return out

        # A term asked about on its own ("What is a Class I recall?"): its fixed definition, no
        # query. The pattern matches the whole question ("what is <term>", no device, person
        # or symptom) and the answer is a fixed definition, so a refusal made by the classifier
        # alone gives way; one made by a guardrail rule never does. Help replies stay first.
        if (intent and intent.kind == intents.GLOSSARY and not route.get('rule_hits')
                and route['reply_kind'] in (None, 'medical_refusal', 'scope')):
            if route['reply_kind'] is not None:
                sections.clear()                      # the classifier's refusal or scope reply
                out['rule_hits'] = [*out['rule_hits'], GLOSSARY_OVER_MODEL]
            sections.append({'kind': 'glossary', 'text': templates.GLOSSARY[intent.term]})
            out['intent_used'] = True
            return done('glossary')
        if route['reply_kind'] in ('help', 'scope'):
            return done(route['reply_kind'])
        # "Which insulin pumps had the most deaths in 2025?": a top list from the search index (no
        # BigQuery). Only for a question with no refusal and no guardrail rule hit at all. When its
        # words name no device type or company (ranking_scope), the question is answered as
        # before: "the most recent recall for the MiniMed 670G" is about one device.
        con = getattr(self.index, 'con', None)
        if (intent and intent.kind == intents.RANKING and con is not None
                and route['reply_kind'] is None and not route.get('out_of_scope')
                and not route.get('rule_hits')):
            res = rankings.answer(intent, con)
            if res['status'] != 'ranking_scope':
                sections.extend(res['sections'])
                out['ranking'] = res['ranking']
                out['intent_used'] = True
                return done(res['status'])
        # "How many Class I recalls were there in 2024?": a count with the recall finder's filters.
        # None when its words name no device type, company or single device: answered as before.
        if (intent and intent.kind == intents.RECALL_LIST and con is not None
                and route['reply_kind'] is None and not route.get('out_of_scope')
                and not route.get('rule_hits')):
            # a device page's entry when the question names none; the previous answer's entry only
            # when the question refers back to it ("its recalls"): otherwise a count is FDA-wide
            back = carry if carry and REFERS_BACK.search(question) else None
            res = recall_lists.answer(intent, con, self.index, entry=entity or back)
            if res is not None:
                sections.extend(res['sections'])
                out['recall_list'] = res['recall_list']
                out['intent_used'] = True
                if not entity and back and not intent.scope:
                    out['context_used'] = CONTEXT_ENTITY     # rule 4: the previous answer's entry
                return done(res['status'])
        # "What is P970003?": the PMA from the search index (no BigQuery), with the site's devices
        # that cite it. Only with no refusal and no guardrail rule hit, as rankings.
        lookup = getattr(self.index, 'pma_record', None)
        if (intent and intent.kind == intents.PMA_LOOKUP and not intent.scope.startswith(('P', 'N'))
                and route['reply_kind'] is None and not route.get('out_of_scope')
                and not route.get('rule_hits')):
            # a 510(k), De Novo or HDE number: no records here; its kind and FDA's database
            sections.append({'kind': 'premarket_number', 'text': render.other_number(intent.scope)})
            out['intent_used'] = True
            return done('premarket_number')
        plain = (route['reply_kind'] is None and not route.get('out_of_scope')
                 and not route.get('rule_hits'))

        def pma_answer(number: str) -> dict:
            rec = lookup(number)
            sections.append({'kind': 'pma', 'text': '\n'.join(render.pma_record(number, rec))})
            out['pma'] = ({'pma_number': rec['pma']['pma_number'],
                           'device_name': rec['pma'].get('device_name')} if rec else None)
            out['intent_used'] = True
            return done('pma' if rec else 'not_found')

        if intent and intent.kind == intents.PMA_LOOKUP and lookup is not None and plain:
            return pma_answer(intent.scope)
        # No label passed its threshold ("How many deaths has the HeartMate 3 had?" scored
        # 0.768 for counts against 0.77). Refusals and fixed replies are settled above, so the
        # summary fallback below only ever answers a factual question.
        fallback = not route['run_queries']
        if fallback and route['reply_kind'] == 'medical_refusal':
            return done('refused')
        # "DreamStation vs AirSense 10" names no fact: a comparison of their summaries, so an
        # entry the search cannot settle gets "which one?" (ambiguous), not "unclear".
        if (fallback and route['reply_kind'] is None and not route.get('rule_hits')
                and intent is not None and intent.kind == intents.COMPARE):
            out['run_queries'] = list(SUMMARY_FALLBACK)
            out['rule_hits'] = [*out['rule_hits'], COMPARE_SUMMARY]
            fallback = False
        if fallback and route['reply_kind'] is None and named_event_types(question):
            out['run_queries'] = ['counts']
            out['rule_hits'] = [*out['rule_hits'], EVENT_WORD_COUNTS]
            fallback = False

        def unclear() -> dict:
            sections.append({'kind': 'unclear', 'text': templates.UNCLEAR})
            return done('unclear')

        if entity:
            keys = [{'entity_type': entity[0], 'entity_id': entity[1]}]
        else:
            # A PMA number stands for the site devices that cite it ("How many deaths for devices
            # approved under P150033?", "compare P180008 and P170011"). It is read before the
            # device search: that search is typo-tolerant and matched P numbers to unrelated
            # model numbers at 0.92 (P150033 -> a face mask, P180008 -> a hip system; preview,
            # 2026-12-14), as the search box already avoids (api/app.py). Known limit: a question
            # naming a device and a PMA number gets only the number's devices.
            by_pma, number = self._by_pma_number(question)
            if by_pma is not None:
                res = by_pma
            elif number:
                if lookup is not None and plain:
                    return pma_answer(number)     # no site device cites it: the PMA itself
                res = search.Resolution('none', [], number)   # never matched loosely
            else:
                res = self.index.resolve(question)
            out['search'] = self._search_dict(res)
        if not entity and carry and not fallback and res.status == 'none' and not res.phrase:
            # Rule 4: no device named here; the previous answer's entity is used. Only for a
            # question with a label or an event word: "ok" alone gets UNCLEAR, not a summary.
            keys = [{'entity_type': carry[0], 'entity_id': carry[1]}]
            out['context_used'] = CONTEXT_ENTITY
        elif not entity:
            if fallback and res.status not in ('resolved', 'several'):
                return unclear()        # no clear device either: ask to rephrase
            if res.status == 'none':
                if res.phrase:
                    sections.append({'kind': 'not_found',
                                     'text': templates.NOT_FOUND_SEARCH.format(
                                         phrase=res.phrase)})
                    return done('not_found')
                sections.append({'kind': 'need_device',
                                 'text': templates.NEED_DEVICE})
                return done('need_device')
            if res.status == 'ambiguous':
                sections.append({'kind': 'ambiguous', 'text': '\n'.join(
                    render.ambiguous(res.phrase, res.matches))})
                return done('ambiguous')
            # "X vs X" can resolve both parts to one entity: keep it once.
            keys = list({h.id: self.index.query_key(h)
                         for h in res.matches}.values())
            if len(keys) > MAX_ENTITIES:
                sections.append({'kind': 'note', 'text':
                                 templates.TOO_MANY.format(n=MAX_ENTITIES)})
                keys = keys[:MAX_ENTITIES]

        if fallback:
            sections.append({'kind': 'note', 'text': templates.SUMMARY_FALLBACK_NOTE})
            out['run_queries'] = list(SUMMARY_FALLBACK)
        budget = (ql_backend.Budget() if self.max_gb is None
                  else ql_backend.Budget(max_gb=self.max_gb))
        asked = set(out['run_queries'])
        # "X vs Y": the facts fetched for each entry also give one side-by-side table, which
        # takes the place of each entry's counts, problems and recalls (no extra query). Only
        # for two or more entries and a question with no refusal and no rule hit.
        comparing = (intent is not None and intent.kind == intents.COMPARE and len(keys) >= 2
                     and route['reply_kind'] is None and not route.get('out_of_scope')
                     and not route.get('rule_hits'))
        collected: list[dict] = []
        try:
            for key in keys:
                sections.extend(self._entity_sections(
                    key, asked, budget, out, collect=collected,
                    skip=COMPARE_REPLACES if comparing else frozenset()))
        except ql_backend.QueryBudgetExceeded:
            logging.warning('Over budget (question of %d characters)', len(question))
            sections.append({'kind': 'budget', 'text': templates.BUDGET})
            return done('budget')
        except DATA_ERRORS:
            logging.exception('Query layer failed')
            sections.append({'kind': 'error', 'text': templates.SERVICE_DOWN})
            return done('error')
        finally:
            out['budget_gb'] = {'max': budget.max_gb,
                                'spent': round(budget.spent_gb, 4)}

        found = {e['type'] for e in out['entities'] if e['found']}
        if comparing:
            compared = [f for f in collected if f['entity']['found']][:compare.MAX_ENTRIES]
            if len(compared) >= 2:
                sections.append(compare.section(compare.table(compared), compared, intent.metric))
                out['intent_used'] = True
            else:   # fewer than two found: the found entry's own sections, as without a table
                for facts in compared:
                    eid = facts['entity']['id']
                    at = next(i for i, sec in enumerate(sections)
                              if sec['kind'] == 'headline' and sec.get('entity') == eid) + 1
                    while (at < len(sections) and sections[at].get('entity') == eid
                           and sections[at]['kind'] == 'identity'):
                        at += 1                               # after identity, as SECTION_ORDER
                    sections[at:at] = self._fact_sections(facts, asked, COMPARE_REPLACES)
        model_links = any(e.get('model_reports') for e in out['entities']
                          if e['found'] and e['type'] == 'device')
        sections.append({'kind': 'footer', 'text': '\n'.join(render.footer(
            found, out['sources'], out['data_as_of'], model_links))})
        return done('answered' if found else 'not_found')

    def _entity_sections(self, key: dict, asked: set[str],
                         budget: ql_backend.Budget, out: dict, collect: list | None = None,
                         skip: frozenset = frozenset()) -> list[dict]:
        """Fetches one entity's facts and renders its sections.

        Args:
          key: {'entity_type': ..., 'entity_id': ...}.
          asked: The router's run_queries.
          budget: The question's budget, shared by every query.
          out: The answer being built; entities and sources are added to it.
          collect: If given, the device_summary() result is appended to it (comparisons).
          skip: Sections not rendered (a comparison's table shows them).

        Returns:
          The headline and the asked sections, in SECTION_ORDER.
        """
        et, eid = key['entity_type'], key['entity_id']
        facts = summary.device_summary(self.backend, et, eid, budget,
                                       names=getattr(self.index, 'titles', None),
                                       premarket='premarket' in asked)
        if collect is not None:
            collect.append(facts)
        has_reports = bool(facts['counts']['total_reports'])
        out['entities'].append({**facts['entity'], 'total_reports':
                                facts['counts']['total_reports'],
                                'model_reports': facts['counts']['model_reports']})
        self._cite(facts, out)
        blocks = {}
        if facts['entity']['found']:
            if 'identity' in asked:
                ident = summary.identity(self.backend, et, eid, budget)
                self._cite(ident, out)
                blocks['identity'] = render.identity(ident)
            if 'counts' in asked and 'counts' not in skip:
                blocks['counts'] = render.counts(facts)
            if 'problems' in asked and has_reports and 'problems' not in skip:
                blocks['problems'] = render.problems(facts)
            if 'recalls' in asked and 'recalls' not in skip:
                blocks['recalls'] = render.recalls(facts)
            if 'premarket' in asked:
                blocks['premarket'] = render.premarket(facts)
            if 'narratives' in asked and has_reports:
                blocks['narratives'] = self._narratives(
                    et, eid, asked_event_types(out['question']), budget, out)
        result = [{'kind': 'headline', 'entity': eid,
                   'text': render.headline(facts)}]
        for kind in SECTION_ORDER:
            if blocks.get(kind):
                result.append({'kind': kind, 'entity': eid,
                               'text': '\n'.join(blocks[kind])})
        return result

    @staticmethod
    def _fact_sections(facts: dict, asked: set[str], kinds: frozenset) -> list[dict]:
        """The counts / problems / recalls sections of fetched facts, in SECTION_ORDER (no
        query): for an entry whose comparison did not happen."""
        has_reports = bool(facts['counts']['total_reports'])
        render_fn = {'counts': render.counts, 'problems': render.problems, 'recalls': render.recalls}
        out = []
        for kind in SECTION_ORDER:
            if kind in kinds and kind in asked and (kind != 'problems' or has_reports):
                lines = render_fn[kind](facts)
                if lines:
                    out.append({'kind': kind, 'entity': facts['entity']['id'], 'text': '\n'.join(lines)})
        return out

    def _narratives(self, et: str, eid: str, event_types: tuple[str, ...],
                    budget: ql_backend.Budget, out: dict) -> list[str]:
        """Report texts. Narratives are the only optional part that can be large: the texts of
        several event types span many months of maude_text. Over the cap, one event type at a
        time is tried (Death, Injury, Malfunction), skipping a type without texts. The cap is
        checked by a dry run before the texts are read, so a refused try costs only its first
        step (which reports, about 10 MB). If none fits, a note; the facts stay."""
        tries = [event_types] + ([(t,) for t in event_types] if len(event_types) > 1 else [])
        for i, types in enumerate(tries):
            try:
                narr = summary.narratives(self.backend, et, eid, budget=budget,
                                          event_types=types)
            except ql_backend.QueryBudgetExceeded:
                logging.warning('Narratives over budget: %s %s', eid, '+'.join(types))
                continue
            if i and not narr.get('excerpts'):
                continue                # no texts of this type: try the next one
            self._cite(narr, out)
            lines = render.narratives(narr)
            if i:
                lines.append(templates.NARRATIVES_NARROWED.format(events=types[0].lower()))
            return lines
        if len(event_types) == 1:
            return [templates.NARRATIVES_BUDGET_ONE.format(events=event_types[0].lower())]
        return [templates.NARRATIVES_BUDGET]

    @staticmethod
    def _cite(result: dict, out: dict) -> None:
        out['sources'].extend(result.get('sources', []))
        out['data_as_of'].update(result.get('data_as_of') or {})
