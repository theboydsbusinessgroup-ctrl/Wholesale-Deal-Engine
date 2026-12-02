import io
import json
import unittest
from datetime import date
from wholesale.engine import screen
from wholesale.probate import classify, decedent_name, match_parcels, parse_filings, research, to_lead

TODAY = date(2026, 12, 1)

def row(n, case, court, filed, status, ctype, subtype, style):
    cells = dict(Td11=f'<a class="doclinks">{case}</a>', Td10=court, Td9=filed, Td17=status, Td8=ctype, Td7=subtype, TdStyle=style)
    return ''.join(f'<td id="ctl00_ContentPlaceHolder1_ListViewCases_ctrl{n}_{k}" style="x">\n {v}</td>' for k, v in cells.items())

# Synthetic names only; this repository is public.
PAGE = '<table>' + ''.join([
    row(0, 'W000001', '', '11/24/2026', 'Open', 'WILLS FOR SAFE KEEPING', 'AFFIDAVIT OF TESTATOR', 'TESTPERSON ALPHA, TESTATOR'),
    row(1, '900001', '3', '11/24/2026', 'Open', 'PROBATE OF WILL (INDEPENDENT ADMINISTRATION)', 'APP FOR PROBATE OF WILL AND ISSUANCE OF LETTERS TESTAMENTARY', 'IN THE ESTATE OF: SYNTH Q. SAMPLEDOE, JR., DECEASED'),
    row(2, '900002', '5', '11/24/2026', 'Open', 'GUARDIANSHIP OF AN ADULT', 'APP FOR GUARDIANSHIP', 'IN THE GUARDIANSHIP OF: TESTPERSON BETA, INCAPACITATED'),
    row(3, '900003', '2', '11/24/2026', 'Open', 'DEPENDENT ADMINISTRATION', 'APP FOR ADMINISTRATION', 'IN THE ESTATE OF: MOCK RIVERTEST, DECEASED'),
    row(10, '900004', '1', '11/24/2026', 'Open', 'PROBATE OF WILL (ALL OTHER ESTATE PROCEEDINGS)', 'APP FOR PROBATE OF WILL AS MUNIMENT OF TITLE', 'IN THE ESTATE OF: FAKE NAMEONLY, DECEASED'),
]) + '</table>'

class FakeResponse(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): self.close()

def hcad(rows_by_last):
    calls = []
    def opener(url, timeout):
        calls.append(url)
        last = next((k for k in rows_by_last if k in url), None)
        return FakeResponse(json.dumps({'features': [{'attributes': r} for r in rows_by_last.get(last, [])]}).encode())
    opener.calls = calls
    return opener

PARCEL = {'acct_num': '9999999999999', 'tax_year': '2026', 'owner_name_1': 'SAMPLEDOE SYNTH Q', 'owner_name_2': None, 'owner_name_3': None,
          'site_str_num': 100, 'site_str_name': 'TEST', 'site_str_sfx': 'ST', 'site_city': 'HOUSTON', 'site_zip': '77001',
          'state_class': 'A1', 'total_appraised_val': 150000, 'total_market_val': 150000, 'activeAccount_flag': 'Y'}

class ProbateTests(unittest.TestCase):
    def test_parse_keeps_row_order_and_iso_dates(self):
        filings = parse_filings(PAGE)
        self.assertEqual([f['case_number'] for f in filings], ['W000001', '900001', '900002', '900003', '900004'])
        self.assertEqual(filings[1]['filed_at'], '2026-11-24')
        self.assertEqual(filings[1]['court'], '3')

    def test_living_person_matters_are_excluded(self):
        filings = parse_filings(PAGE)
        self.assertIsNone(classify(filings[0])[0])  # will deposit by a living testator
        self.assertIsNone(classify(filings[2])[0])  # guardianship

    def test_independent_is_not_misread_as_dependent(self):
        filings = parse_filings(PAGE)
        self.assertEqual(classify(filings[1])[0], 'independent_administration')
        self.assertEqual(classify(filings[3])[0], 'dependent_administration')
        self.assertEqual(classify(filings[4])[0], 'muniment_of_title')

    def test_name_parsing_drops_suffix_and_punctuation(self):
        self.assertEqual(decedent_name('IN THE ESTATE OF: SYNTH Q. SAMPLEDOE, JR., DECEASED'), ('SAMPLEDOE', 'SYNTH', 'Q'))
        self.assertEqual(decedent_name('IN THE ESTATE OF: CHAR  LEE GARZA-TEST, DECEASED'), ('GARZA-TEST', 'CHAR', 'LEE'))
        self.assertIsNone(decedent_name('IN THE ESTATE OF: MONONYM, DECEASED'))

    def test_only_exact_full_name_matches_become_parcels(self):
        opener = hcad({'SAMPLEDOE': [PARCEL, dict(PARCEL, acct_num='8888888888888', owner_name_1='SAMPLEDOE SYNTHIA')]})
        status, parcels = match_parcels(('SAMPLEDOE', 'SYNTH', 'Q'), opener)
        self.assertEqual(status, 'exact_name_match_only')
        self.assertEqual([p['acct_num'] for p in parcels], ['9999999999999'])
        self.assertIn("SAMPLEDOE+SYNTH%25", opener.calls[0])

    def test_estate_of_suffix_on_roll_still_matches(self):
        opener = hcad({'RIVERTEST': [dict(PARCEL, owner_name_1='RIVERTEST MOCK ESTATE OF')]})
        self.assertEqual(match_parcels(('RIVERTEST', 'MOCK', ''), opener)[0], 'exact_name_match_only')

    def test_common_names_and_partial_matches_yield_no_parcel(self):
        self.assertEqual(match_parcels(('X', 'Y', ''), hcad({'X': [PARCEL] * 25})), ('name_too_common', []))
        self.assertEqual(match_parcels(('SAMPLEDOE', 'SYNTH', 'Q'), hcad({'SAMPLEDOE': [dict(PARCEL, owner_name_1='SAMPLEDOE SYNTH Z')]})),
                         ('partial_name_matches_only', []))

    def test_apostrophe_is_escaped_in_query(self):
        opener = hcad({})
        match_parcels(("O'TEST", 'ANNE', ''), opener)
        self.assertIn("O%27%27TEST", opener.calls[0])

    def test_probate_lead_is_always_blocked_by_screen(self):
        filing = parse_filings(PAGE)[3]
        lead = to_lead(filing, 'dependent_administration', 'note', dict(PARCEL, _source_url='https://example.org/hcad'), TODAY)
        lead['asking_price'] = 1  # a tempting figure must not unblock a record signal
        result = screen(lead, [], TODAY)
        self.assertEqual(result['status'], 'REVIEW_REQUIRED')
        self.assertTrue(any(b.startswith('probate record is a research signal') for b in result['blockers']))
        self.assertIn('dependent administration; court order of sale likely required', result['blockers'])
        self.assertEqual(lead['address'], '100 TEST ST, Houston, TX 77001')

    def test_research_end_to_end_with_fakes(self):
        import wholesale.probate as probate
        original = probate.fetch_filings
        probate.fetch_filings = lambda s, e, o=None: parse_filings(PAGE)
        try:
            leads, summary = probate.research(date(2026, 11, 24), date(2026, 11, 24), hcad_opener=hcad({'SAMPLEDOE': [PARCEL]}), today=TODAY, pause=0)
        finally:
            probate.fetch_filings = original
        self.assertEqual((summary['filings'], summary['excluded_non_estate'], summary['estates'], summary['leads']), (5, 2, 3, 1))
        self.assertEqual(leads[0]['seller_channel'], 'probate_record_signal')
        with self.assertRaises(ValueError):
            research(date(2026, 11, 2), date(2026, 11, 1))

if __name__ == '__main__':
    unittest.main()
