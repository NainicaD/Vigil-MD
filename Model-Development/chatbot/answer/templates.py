"""The fixed text of every answer: only the blanks are filled in.

Rules (README, "Handoff: building the answer"):
  - Only numbers returned by the query layer; "N reports describe...", never a
    safety judgement (a test rejects every word in BANNED_WORDS).
  - MAUDE counts reports, not failure rates, and a report does not prove that
    the device caused the event.
  - For a device (UDI-linked entity), say "reports linked by UDI". When some
    reports without a UDI were matched to it by their device details (the
    matching model), say how many, also per event type, and that a match can
    be wrong. The text says "matched by device details", not "model": what
    matters to the reader is that these reports carry no UDI.
  - A possible match (a report whose details match the device and another
    one) is never in a total: it gets its own line, "Possible matches".
  - (b)(4) and (b)(6) in report text mark text the FDA withheld.

The medical refusal, scope and help replies are in query_router/guardrails.py.
Editing a template changes templates_fingerprint(), which every answer records.
"""

import hashlib

# Headline: one per entity, always shown.
HEADLINE = {
    'device': ('**{name}**{company}: {reports} linked by UDI in FDA MAUDE'
               '{span}.'),
    # A device whose total includes reports matched by the matching model
    # (reports without a UDI); device_matched_all: none of them has a UDI.
    'device_model': ('**{name}**{company}: {reports} in FDA MAUDE{span} '
                     "({udi} with this device's UDI, {model} matched by device "
                     'details).'),
    'device_matched_all': ('**{name}**{company}: {reports} in FDA MAUDE{span}, '
                           'matched by device details, not by UDI.'),
    'product_code': '**Product code {code}**{title}: {reports} in FDA MAUDE'
                    '{span}.',
    'manufacturer': ('**{name}** (manufacturer): {reports} naming this '
                     'manufacturer in FDA MAUDE{span}.'),
}
NOT_FOUND = ('I found **{name}** in the device list, but no FDA MAUDE reports '
             'or recalls for it.')
NO_REPORTS = 'No FDA MAUDE reports were found for **{name}**.'

# Sections, in the order they are shown.
IDENTITY_DEVICE = ('**Who makes it:** {name} is listed in FDA GUDID by '
                   '{company}.{models}{codes}')
IDENTITY_OTHER = '**What it is:** {title}.{names}{codes}'
COUNTS = '**Reports by event type:** {by_type}.'
COUNTS_YEARS = 'Reports per year (latest {n} years with reports): {years}.'
PROBLEMS_DEVICE = '**Most reported device problems:** {terms}.'
PROBLEMS_PATIENT = '**Most reported patient problems:** {terms}.'
PROBLEMS_NO_HARM = '{n} said there was no patient harm.'
PROBLEMS_NONE = '**Problems:** no problem terms are recorded in these reports.'
RECALLS = '**Recalls:** {n} found{matched}. Newest first:'
RECALL_ITEM = '- {klass}, {date}{status}{count}: {reason}{action}'
RECALLS_MORE = '- …and {n} more.'
RECALLS_NONE = '**Recalls:** none found{matched}.'
RECALL_MATCH = {
    'device': ' whose product description names this device',
    'product_code': ' for this product code',
    'manufacturer': ' by this manufacturer',
}
# Premarket submissions (the 'premarket' label; query_layer summary.summarize_premarket). The
# note is always added: an approval is not a safety rating, and no PMA does not mean unapproved.
PREMARKET = '**Premarket approval and clearance:** {n} {what}{matched}:'
PREMARKET_WHAT_ONE = {'device': 'premarket submission', 'product_code': 'PMA', 'manufacturer': 'PMA'}
PREMARKET_WHAT_MANY = {'device': 'premarket submissions', 'product_code': 'PMAs', 'manufacturer': 'PMAs'}
PREMARKET_MATCH = {
    'device': " in this device's GUDID records",
    'product_code': ' with this product code (510(k) clearances are not included)',
    'manufacturer': ' whose applicant name matches this manufacturer',
}
PREMARKET_PMA_ITEM = '- PMA {number}{name}: {decision}{date}, {supplements}{cited}.'
PREMARKET_PMA_UNKNOWN = '- PMA {number}: not in the FDA PMA data this service holds.'
PREMARKET_OTHER_ITEM = '- {kind} {number}.'
PREMARKET_MORE = '- …and {n} more.'
PREMARKET_NONE = {
    'device': ("**Premarket approval and clearance:** this device's GUDID records name no "
               'premarket submission.'),
    'product_code': '**Premarket approval and clearance:** no PMA has this product code.',
    'manufacturer': ('**Premarket approval and clearance:** no PMA applicant name matches '
                     'this manufacturer.'),
}
PREMARKET_UNAVAILABLE = ('**Premarket approval and clearance:** not available in this data '
                         'yet.')
PREMARKET_NOTE = ('An FDA approval or clearance does not mean a device is free of problems: '
                  'see the reports and recalls. A device without a PMA is often cleared through '
                  '510(k) or exempt. Details are in the FDA databases (PMA and 510(k)).')
# A PMA number in the question (answer/intents.py PMA_LOOKUP), answered from the search index.
PMA_RECORD = ('**PMA {number}{name}:** {decision}{date}{applicant}. {supplements}.{devices}')
PMA_RECORD_DEVICES = ' On this site, {n} {devices} cite it in their GUDID records: {names}.'
PMA_RECORD_NO_DEVICES = ' No device on this site cites it in its GUDID records.'
# A 510(k), De Novo or HDE number: this service holds no records for these (PMA data only).
OTHER_NUMBER = ("**{kind} {number}:** this is {article} {kind} number ({meaning}). This "
                "service holds FDA's PMA records, not {kind} records, so it cannot show this one "
                "here. FDA's {kind} database has it: {url}")
_FDA_DB = 'https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/'
OTHER_NUMBER_NAME = {'K': '510(k)', 'DEN': 'De Novo', 'H': 'HDE'}
OTHER_NUMBER_ARTICLE = {'K': 'a', 'DEN': 'a', 'H': 'an'}
OTHER_NUMBER_MEANING = {'K': 'premarket notification, a clearance',
                        'DEN': 'a De Novo classification request',
                        'H': 'a humanitarian device exemption'}
OTHER_NUMBER_URL = {'K': _FDA_DB + 'cfpmn/pmn.cfm?ID={number}',
                    'DEN': _FDA_DB + 'cfpmn/denovo.cfm?ID={number}',
                    'H': _FDA_DB + 'cfhde/hde.cfm?id={number}'}
PMA_NOT_FOUND = ('**PMA {number}:** this number is not in the FDA PMA data this service holds. '
                 'Check the number, or look it up in the FDA PMA database.')
PREMARKET_KIND = {'510k': '510(k)', 'hde': 'HDE', 'de_novo': 'De Novo', 'other': 'Other number'}
# Only the decision codes FDA documents (openFDA devicepma.yaml); others are shown as written.
PREMARKET_DECISION = {'APPR': 'approved', 'WTDR': 'withdrawn', 'DENY': 'denied',
                      'LE30': '30-day notice accepted', 'GT30': 'no decision in 30 days',
                      'APRL': 'reclassified after approval', 'APWD': 'withdrawn after approval',
                      'APCV': 'converted after approval'}

NARRATIVES = ('**What the reports describe** ({n}, taking the event types in '
              'turn, newest first within each):')
NARRATIVE_ITEM = '- *{event}, received {date}* (report {key}): "{text}"'
NARRATIVES_ONE_TYPE = ('**What the {events} reports describe** ({n}, newest '
                      'first):')
NARRATIVES_NONE_OF_TYPE = ('**What the {events} reports describe:** no {events} report '
                           'texts were found for this {kind}.')
NARRATIVES_NONE = ('**What the reports describe:** no report texts were found '
                   'for this {kind}.')
NARRATIVES_BUDGET = ('**What the reports describe:** reading these report texts would '
                     'go over the cost limit of one question. Ask about one event type, '
                     'for example "describe the death reports", or about one device '
                     'instead of a product code or company.')
NARRATIVES_BUDGET_ONE = ('**What the {events} reports describe:** reading these report texts '
                         'would go over the cost limit of one question.')
NARRATIVES_NARROWED = ('(All event types together are over the cost limit of one question, '
                       'so the {events} reports are shown here. Ask about another event '
                       'type to see its reports.)')
WITHHELD_NOTE = ('(b)(4) and (b)(6) mark text the FDA withheld (confidential '
                 'or personal).')

# Always last.
DISCLAIMER = ('MAUDE reports are sent in by manufacturers, health '
              'professionals and patients. A report does not prove that the '
              'device caused the event, and report counts are not failure '
              'rates.')
UDI_NOTE = ('Reports without a UDI are not linked to a device, so the real '
            'number can be higher.')
# Per event type, when some of that type's reports were matched by device details.
COUNTS_MATCHED = '{n} matched'
# Possible matches (device only): a report whose details match this device and another one.
# Never in a total; {reports} is e.g. "1 report" or "12 reports", {their} "its" or "their",
# {they} "it is" or "they are", {others} the other devices by name ("PENTAX (HOYA CORPORATION)
# or 2 other devices") or POSSIBLE_ANOTHER when their names are not known.
POSSIBLE_MATCHES = ('**Possible matches:** {reports} may also be about this '
                    'device: {their} details match this device and {others}, '
                    'so {they} not counted here.')
POSSIBLE_ANOTHER = 'another one'
# When a device's total includes reports matched by device details.
MODEL_LINK_NOTE = ('Reports without a UDI were matched to devices by their '
                   'details (manufacturer, model and catalog number, product '
                   'code), and a match can be wrong. Reports that could not be '
                   'matched are not counted, so the real number can be higher.')
SOURCES = '**Sources:** {tables} (BigQuery, data as of {as_of}).'
SOURCE_NAMES = {
    'entity_catalog': 'FDA MAUDE and GUDID',
    'entity_counts': 'FDA MAUDE reports',
    'entity_problems': 'MAUDE problem codes',
    'entity_recalls': 'FDA recalls and enforcement',
    'entity_reports': 'FDA MAUDE reports',
    'entity_possible_reports': 'FDA MAUDE reports',
    'maude_text': 'MAUDE report text',
    'device_catalog': 'FDA GUDID',
    'entity_premarket': 'FDA PMA and GUDID premarket submissions',
}

# Before the summary shown when no part of the question was recognised but the device was.
SUMMARY_FALLBACK_NOTE = ("I wasn't sure which part you wanted, so here is a summary of what "
                         'FDA reports and recalls say.')

# Replies when there is nothing to look up or something went wrong.
UNCLEAR = ("I'm not sure what you're asking. I can tell you how many reports "
           'a device has (deaths, injuries, malfunctions), what problems are '
           'reported, whether it was recalled, what the reports describe, or '
           'who makes it. Could you rephrase?')
NEED_DEVICE = ('Which device do you mean? Give its brand name (for example '
               '"DreamStation"), the company, or its 3-letter FDA product '
               'code.')
NOT_FOUND_SEARCH = ('I couldn\'t find "{phrase}" in the FDA device list. Try '
                    'the brand name, the company, or the 3-letter FDA product '
                    'code.')
AMBIGUOUS = '"{phrase}" matches more than one entry. Which one do you mean?'
AMBIGUOUS_ITEM = '- {title}{subtitle} ({reports})'
TOO_MANY = 'I can compare up to {n} devices at a time; here are the first {n}.'
BUDGET = ('That question needs more data than I can read for one question. '
          'Try asking about a single device, or one part at a time (for '
          'example its recalls).')
SERVICE_DOWN = ("I can't reach the FDA data right now. Please try again in a "
                'few minutes.')

# Report texts and recall reasons are quoted from the FDA and may contain them.
# Glossary answers (answer/intents.py GLOSSARY_TERMS keys). Definitions follow FDA's: recall
# classes 21 CFR 7.3, MAUDE event types 21 CFR 803.3. No counts here: numbers would go stale.
GLOSSARY = {
    # Premarket terms follow FDA's pages on PMA, PMA supplements, 510(k), De Novo and HDE
    # (checked 2026-12-13); the cited rules are the ones those pages cite.
    'pma': (
        '**PMA (premarket approval):** FDA\'s scientific and regulatory review for Class III '
        'devices, the strictest of the three device classes. The company needs FDA\'s approval '
        'before it may sell the device, and later changes are approved as PMA supplements '
        '(21 CFR Part 814). An approval is not a rating: reports and recalls show what happened '
        'after it.'
    ),
    'pma_supplement': (
        '**PMA supplement:** a request to FDA to approve a change to a device that already has '
        'an approved PMA, for example to its design, labeling or manufacturing. Some smaller '
        'changes are reported to FDA in other ways (21 CFR 814.39).'
    ),
    '510k': (
        '**510(k) (premarket notification):** the company shows FDA that the device is '
        'substantially equivalent to a device already legally on the market (its predicate). '
        'If FDA agrees, it clears the device for sale: FDA clears a 510(k), it does not approve '
        'it (21 CFR 807, Subpart E).'
    ),
    'de_novo': (
        '**De Novo:** a way to market a new kind of device that has no predicate, when general '
        'controls, or general and special controls, are enough for it. FDA grants or declines '
        'the request; a granted device is placed in Class I or Class II (21 CFR 860.220 to '
        '860.260).'
    ),
    'hde': (
        '**HDE (humanitarian device exemption):** for a humanitarian use device, meant for a '
        'disease or condition that affects not more than 8,000 people in the United States a '
        'year. It is exempt from the effectiveness requirements that apply to a PMA, and its '
        'sale for profit is limited (FD&C Act section 520(m)).'
    ),
    'pma_vs_510k': (
        '**PMA and 510(k):** two ways FDA allows a device on the market. A **PMA** is FDA\'s '
        'approval after its own review of the device, used for Class III devices (21 CFR Part '
        '814). A **510(k)** is a clearance: the company shows the device is substantially '
        'equivalent to one already legally on the market (21 CFR 807, Subpart E). Neither is a '
        'rating of the device: reports and recalls show what happened after it.'
    ),
    'class_1': (
        "**Class I recall:** the most serious of FDA's three recall classes. FDA uses it when"
        ' there is a reasonable chance that using the device, or being exposed to it, will '
        'cause serious health problems or death. The company starts the recall; FDA sets its '
        'class (21 CFR 7.3).'
    ),
    'class_2': (
        '**Class II recall:** FDA uses it when using the device, or being exposed to it, may '
        'cause health problems that are temporary or medically reversible, or when the chance'
        ' of serious health problems is remote (21 CFR 7.3).'
    ),
    'class_3': (
        '**Class III recall:** FDA uses it when using the device, or being exposed to it, is '
        'not likely to cause health problems, but the device still breaks FDA rules, for '
        'example on its labeling or manufacturing (21 CFR 7.3).'
    ),
    'recall_classes': (
        '**Recall classes:** FDA puts every recall in one of three classes by how likely the '
        'problem is to harm someone. **Class I:** a reasonable chance of serious health '
        'problems or death. **Class II:** health problems that are temporary or medically '
        'reversible, or a remote chance of serious ones. **Class III:** not likely to cause '
        'health problems (21 CFR 7.3). The class describes the recall, not how often the '
        'device fails.'
    ),
    'recall': (
        "**Recall:** a company's action to correct a device (repair, adjust, relabel, update "
        'its software) or to remove it from use, because it breaks FDA rules or may harm '
        'people. FDA classifies each recall as Class I, II or III. The recalls here come from'
        " FDA's device recall data; one recall can cover several products."
    ),
    'enforcement': (
        "**Enforcement report:** FDA's weekly public list of recalls, with each recall's "
        "class and status. The enforcement records here come from FDA's device enforcement "
        'data and are linked to the recall records by their recall number: both describe the '
        'same recall, from two FDA sources.'
    ),
    'udi': (
        "**UDI (unique device identifier):** the code on a device's label. It has two parts: "
        'the device identifier (UDI-DI), the same for every unit of one version or model, and'
        ' the production identifier, which changes with the lot, serial number or dates. Many'
        ' MAUDE reports have no UDI; this site then matches the report to a device by its '
        'details.'
    ),
    'udi_di': (
        '**UDI-DI (device identifier):** the fixed part of a UDI. It names the company that '
        "labels the device and the exact version or model, and it is the key of the device's "
        'record in GUDID. A report that carries a UDI-DI is linked to its device exactly: '
        'that is what "with this device\'s UDI" means in the counts.'
    ),
    'product_code': (
        '**Product code:** a three-letter code FDA gives each type of device, for example one'
        ' kind of insulin pump or CPAP machine. Devices from many companies share a product '
        'code, so its counts cover the whole device type.'
    ),
    'maude': (
        "**MAUDE:** FDA's database of medical device reports (MDRs) about deaths, serious "
        'injuries and malfunctions. Manufacturers, importers and user facilities such as '
        'hospitals must send reports in certain cases; health professionals, patients and '
        'others can send them voluntarily. A report does not prove that the device caused the'
        ' event, reports can be incomplete or repeated, and report counts are not failure '
        'rates. This site holds MAUDE reports from 2016 on.'
    ),
    'gudid': (
        "**GUDID:** FDA's Global Unique Device Identification Database, published by the "
        'National Library of Medicine as AccessGUDID. It has one record per device identifier'
        ' (UDI-DI), with the company, brand, model and catalog numbers and product codes. '
        'This site groups GUDID records with the same company and brand into one device page.'
    ),
    'adverse_event': (
        '**Adverse event report:** a MAUDE report about a device. Each has an event type, as '
        'the reporter gave it: **death**; **injury** (a serious injury: life-threatening, '
        'causing permanent damage, or needing medical or surgical treatment to prevent it); '
        '**malfunction** (the device did not work as intended, in a way that could lead to a '
        'death or serious injury if it happened again); or other (21 CFR 803.3). The type is '
        "not FDA's finding about the device."
    ),
    'malfunction': (
        '**Malfunction report:** a MAUDE report saying the device did not meet its '
        'specifications or work as intended. A manufacturer must report a malfunction that '
        'would be likely to cause or contribute to a death or serious injury if it happened '
        'again (21 CFR 803.3).'
    ),
    'injury': (
        '**Injury report:** a MAUDE report of a serious injury: one that is life-threatening,'
        ' causes permanent damage to the body, or needs medical or surgical treatment to '
        'prevent that (21 CFR 803.3). The report says what happened; it does not prove that '
        'the device caused it.'
    ),
    'death': (
        '**Death report:** a MAUDE report in which a death was reported. It does not mean '
        "that the device caused the death: the report records an event during the device's "
        'use, as the reporter described it.'
    ),
    'matched': (
        '**Matched by device details:** many MAUDE reports have no UDI. For those, this '
        "site's matching model compares the report's manufacturer, model and catalog numbers "
        'and product code with GUDID records, and links the report to a device when they '
        'agree. These reports count in the device\'s total, marked "matched by device '
        'details"; a match can be wrong.'
    ),
    'possible_match': (
        '**Possible match:** a report whose device details match two or more devices on this '
        "site, so it may be about any of them. It is never counted in a device's total; each "
        'of those device pages shows it apart, under "Possible matches", and names the other '
        'devices.'
    ),
}

# Rankings (answer/rankings.py): "{metric}" e.g. "death reports" or "Class I recalls", "{years}"
# e.g. " in 2025", "{scope}" e.g. " (insulin pump, Medtronic)". Counts only, never a judgement.
RANKING_TITLE = {
    'device': '**Devices with the most {metric}{years}**{scope}:',
    'manufacturer': '**Companies with the most {metric}{years}**{scope}:',
    'company_devices': '**Companies with the most {metric}{years}**{scope}, counting the reports '
                       'of their devices with these product codes:',
    'product_code': '**Product codes with the most {metric}{years}**{scope}:',
    'year': '**Years with the most {metric}**{scope}:',
}
RANKING_METRICS = {'reports': 'reports', 'deaths': 'death reports', 'injuries': 'injury reports',
                   'malfunctions': 'malfunction reports'}
RANKING_CATEGORIES = {'software': 'software', 'design': 'design', 'manufacturing': 'manufacturing',
                      'component': 'component or supplier', 'labeling': 'labeling'}
RANKING_NONE = 'No {metric} were found{years}{scope}.'
RANKING_CODES = 'FDA product codes counted: {codes}.'
RANKING_NOTES = {
    'device': ('Device counts are the reports linked to each device page: by UDI, or matched by '
               'device details. Possible matches are not counted.'),
    'manufacturer': ('Company counts are the reports that name the company in MAUDE, so one '
                     'company can appear under more than one spelling.'),
    'company_devices': ('Each company is counted by the reports linked to its devices with these '
                        'product codes (by UDI or matched by device details).'),
    'product_code': 'Product code counts are the reports filed under each FDA product code.',
    'recalls': ('Each recalled product counts once, as in the recall finder. A recall describes '
                'a problem the company or FDA found, not how often it happened.'),
    'device_recalls': ('A device is linked to a recall by its product code and its brand name in '
                       'the recall text, as on its device page. Devices whose brand name is missing '
                       'or consists of device words (such as "NA" or "Ventilator") are left out of '
                       'this list: any recall that mentions the word would count for them.'),
}
RANKING_UNNAMED = 'Unnamed device'
RANKING_NO_BRAND = 'no brand name in GUDID'
RANKING_SCOPE_UNKNOWN = ('I could not tell which device type or company "{phrase}" is. Try a '
                         'device type such as insulin pump or CPAP, a company name, or an FDA '
                         'product code such as LZG.')
RANKING_UNSUPPORTED = ('I can rank devices within a company or a device type, and companies or '
                       'product codes within a device type, but not companies or product codes '
                       'within one company. Try asking about its devices instead.')
NEEDS_NEWER_INDEX = ('Rankings by year or by malfunction reports need a newer search index than '
                     'this site has right now. All-time rankings of reports, deaths and injuries '
                     'work already.')

# Comparisons (answer/compare.py): counts side by side, and which count is larger. Never which
# device is better: the notes say why the counts do not answer that.
COMPARE_TITLE = '**Side by side:**'
COMPARE_ROWS = {
    'reports': 'Reports', 'deaths': 'Death reports', 'injuries': 'Injury reports',
    'malfunctions': 'Malfunction reports', 'matched': 'Matched by device details',
    'possible': 'Possible matches (not counted)', 'recalls': 'Recalls',
    'top_problem': 'Most reported device problem', 'years': 'Years with reports',
}
COMPARE_METRICS = {'deaths': 'death reports', 'injuries': 'injury reports',
                   'malfunctions': 'malfunction reports', 'recalls': 'recalls'}
COMPARE_MORE = '{a} has more {what} than {b} ({x} vs {y}).'
COMPARE_SAME = '{a} and {b} have the same number of {what} ({n}).'
COMPARE_MOST = '{a} has the most {what} ({x}), then {rest}.'
COMPARE_CODES_DIFFER = ('These devices have different FDA product codes, so their reports come '
                        'from different kinds of devices and use.')
COMPARE_KINDS_DIFFER = ('These entries are of different kinds (a device, a company or a product '
                        'code), so their counts cover different sets of reports.')
COMPARE_DEVICE_LINKS = ('A device counts the reports linked to it, by UDI or matched by device '
                        'details; a device whose reports seldom carry a UDI or the details to match '
                        'them shows fewer reports than it has.')
COMPARE_NOTE = ('Counts are reports, not failure rates: a device used by more people, or for '
                'more years, gets more reports. A report does not prove that the device caused '
                'the event.')

# Recall lists (answer/recall_lists.py): a count with the recall finder's filters, and its parts.
RECALL_LIST_TOTAL = '**{n} {what}{years}**{scope}.'
RECALL_LIST_COMPANIES = 'Most by company: {items}.'
RECALL_LIST_CATEGORIES = 'By category: {items}.'
RECALL_LIST_CLASSES = 'By class: {items}.'
RECALL_LIST_NEWEST = 'Newest:'
RECALL_LIST_ITEM = '- {date}, {klass}, {firm}: {product}. Reason: {reason}'
RECALL_LIST_NO_CLASS = 'class not listed'
RECALL_LIST_NO_DATE = 'date not listed'
RECALL_LIST_DEVICE_NOTE = ('A device is linked to a recall by its product code and its brand name '
                           'in the recall text, as on its device page.')

# Suggested questions (answer/suggestions.py): fixed wording; names come from the index.
SUGGEST = {
    'counts': 'How many reports does {name} have?',
    'problems': 'What problems are reported for {name}?',
    'recalls': 'Has {name} been recalled?',
    'narratives': 'Show example reports for {name}',
    'identity': 'Who makes {name}?',
    'premarket': 'Was {name} FDA approved or cleared?',
    'compare': 'Compare {a} and {b}',
    'ranking_start': 'Which insulin pumps had the most death reports in {year}?',
    'recall_ranking_start': 'Which companies had the most Class I recalls in {year}?',
    'recall_ranking': 'Which companies had the most {what}recalls{years}?',
    'ranking_other': 'Which {what} had the most {metric}{years}{scope}?',
    'glossary_start': 'What is a Class I recall?',
}
# A glossary term asked about next (answer/intents.py GLOSSARY_TERMS keys).
SUGGEST_TERMS = {
    'pma': 'What is a PMA?', '510k': 'What is a 510(k)?', 'de_novo': 'What is De Novo?',
    'hde': 'What is an HDE?', 'pma_supplement': 'What is a PMA supplement?',
    'pma_vs_510k': 'What is the difference between a PMA and a 510(k)?',
    'class_1': 'What is a Class I recall?', 'class_2': 'What is a Class II recall?',
    'class_3': 'What is a Class III recall?',
    'recall_classes': 'What is the difference between a Class I and a Class II recall?',
    'recall': 'What is a recall?', 'enforcement': 'What is an enforcement report?',
    'udi': 'What is a UDI?', 'udi_di': 'What is a UDI-DI?', 'product_code': 'What is a product code?',
    'maude': 'What is MAUDE?', 'gudid': 'What is GUDID?',
    'adverse_event': 'What is an adverse event report?', 'malfunction': 'What is a malfunction report?',
    'injury': 'What is an injury report?', 'death': 'What is a death report?',
    'matched': 'What does "matched by device details" mean?', 'possible_match': 'What is a possible match?',
}

# Words no template may contain: they would judge a device or advise the user.
BANNED_WORDS = frozenset((
    'safe', 'safer', 'safest', 'unsafe', 'dangerous', 'danger', 'risky',
    'reliable', 'unreliable', 'better', 'worse', 'best', 'worst', 'recommend',
    'should', 'trustworthy', 'concerning', 'alarming', 'good', 'bad', 'high',
    'low', 'rare', 'common', 'only', 'just',
    # inflections, so "Recommended action" or "safely" are caught too
    'recommended', 'recommends', 'recommendation', 'recommendations', 'safely',
    'safety', 'dangerously', 'reliability', 'risk', 'risks', 'riskier', 'trust',
    'trusted', 'advise', 'advised', 'advice'))


def all_templates() -> dict[str, str]:
    """Returns every fixed text in this module, by name."""
    out = {}
    for name, value in globals().items():
        if not name.isupper() or name == 'BANNED_WORDS':
            continue
        if isinstance(value, str):
            out[name] = value
        elif isinstance(value, dict):
            out.update({f'{name}.{k}': v for k, v in value.items()})
    return dict(sorted(out.items()))


def templates_fingerprint() -> str:
    """Returns a 12-character hash of every template (logged per answer)."""
    text = '\n'.join(f'{k}={v}' for k, v in all_templates().items())
    return hashlib.sha256(text.encode()).hexdigest()[:12]
