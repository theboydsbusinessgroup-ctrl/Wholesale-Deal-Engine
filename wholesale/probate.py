"""Read-only probate research lane: Harris County Clerk filings -> HCAD parcel candidates.

Pulls decedent-estate filings from the official County Clerk probate court search, drops
living-person matters (will deposits, guardianships, mental health), and looks for HCAD
parcels whose tax-roll owner name matches the decedent's full name. Output is a list of
engine leads with seller_channel 'probate_record_signal', which the screen always blocks
until personal-representative authority, title, and a lawful contact channel are verified.

No outreach, no contact data, no transaction steps. Live output belongs in ignored data/.
"""
import argparse
import html
import json
import re
import time
from datetime import date, datetime, timedelta
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

CLERK_URL = 'https://www.cclerk.hctx.net/Applications/WebSearch/CourtSearch.aspx?CaseType=Probate'
HCAD_URL = 'https://www.gis.hctx.net/arcgis/rest/services/HCAD/Parcels/MapServer/0/query'
HCAD_FIELDS = ('acct_num,tax_year,owner_name_1,owner_name_2,owner_name_3,site_str_num,site_str_name,'
               'site_str_sfx,site_city,site_zip,state_class,total_appraised_val,total_market_val,'
               'new_owner_date,activeAccount_flag')
P = 'ctl00$ContentPlaceHolder1$'
COLUMNS = {'Td11': 'case_number', 'Td10': 'court', 'Td9': 'filed_at', 'Td17': 'status',
           'Td8': 'case_type', 'Td7': 'subtype', 'TdStyle': 'style'}
SUFFIXES = {'JR', 'SR', 'II', 'III', 'IV', 'V'}
MAX_NAME_HITS = 25

# Administration track -> what it implies about who can sell (Texas Estates Code, summarized
# for research triage only; counsel confirms the actual authority in each case).
TRACKS = (
    ('SMALL ESTATE', 'small_estate_affidavit',
     'Small estate affidavit: generally transfers only homestead real property; heirs, not an executor, hold title. Counsel review required.'),
    ('MUNIMENT OF TITLE', 'muniment_of_title',
     'Muniment of title: no personal representative is appointed; devisees named in the will would need to sign.'),
    ('DEPENDENT ADMINISTRATION', 'dependent_administration',
     'Dependent administration: a sale of estate real property generally needs a court order of sale.'),
    ('INDEPENDENT ADMINISTRATION', 'independent_administration',
     'Independent administration: once letters issue, the executor/administrator generally can sell without a court order, subject to the will and counsel review.'),
    ('LETTERS TESTAMENTARY', 'independent_administration',
     'Letters testamentary requested: authority exists only after letters actually issue.'),
    ('HEIRSHIP', 'heirship_determination',
     'Heirship determination: title passes to heirs; every heir may need to sign.'),
    ('ADMINISTRATION', 'administration_other',
     'Administration type unclear from the index; read the application before drawing conclusions.'),
)

def _text(fragment):
    return html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', fragment))).strip()

def parse_filings(page):
    """Parse the County Clerk results table into one dict per case."""
    rows = {}
    for ctrl, col, cell in re.findall(r'<td id="ctl00_ContentPlaceHolder1_ListViewCases_(ctrl\d+)_(Td\w+)"[^>]*>(.*?)</td>', page, re.S):
        if col in COLUMNS:
            rows.setdefault(ctrl, {})[COLUMNS[col]] = _text(cell)
    filings = []
    for ctrl in sorted(rows, key=lambda c: int(c[4:])):
        row = rows[ctrl]
        if row.get('case_number') and row.get('style'):
            try:
                row['filed_at'] = datetime.strptime(row.get('filed_at', ''), '%m/%d/%Y').date().isoformat()
            except ValueError:
                row['filed_at'] = None
            filings.append(row)
    return filings

def classify(filing):
    """Return (track, note) for a decedent estate, or (None, reason) to exclude it."""
    style, kind = filing.get('style', '').upper(), f"{filing.get('case_type', '')} {filing.get('subtype', '')}".upper()
    if 'ESTATE OF' not in style or 'DECEASED' not in style:
        return None, 'not a decedent estate (will deposit, guardianship, mental health or other living-person matter)'
    for needle, track, note in TRACKS:
        if re.search(r'\b%s\b' % needle, kind):  # word boundary: INDEPENDENT must not match DEPENDENT
            return track, note
    return 'estate_other', 'Estate filing type not recognized; read the case before triage.'

def decedent_name(style):
    """'IN THE ESTATE OF: HENRY T. SMITH, SR., DECEASED' -> ('SMITH', 'HENRY', 'T')."""
    match = re.search(r'ESTATE OF:?\s*(.+?),?\s*DECEASED', style.upper())
    if not match:
        return None
    tokens = [t for t in re.sub(r"[^A-Z\-' ]", ' ', match.group(1)).split() if t not in SUFFIXES]
    if len(tokens) < 2 or any(t in ('AKA', 'A/K/A', 'ALSO', 'KNOWN') for t in tokens):
        return None
    return tokens[-1], tokens[0], ' '.join(tokens[1:-1])

def _norm(name):
    tokens = re.sub(r"[^A-Z\-' ]", ' ', (name or '').upper()).replace('ESTATE OF', ' ').split()
    return ' '.join(t for t in tokens if t not in SUFFIXES)

def match_parcels(name, opener, pause=0.0):
    """Return (status, parcels). Only exact full-name tax-roll matches are returned as parcels."""
    last, first, middle = name
    where = "owner_name_1 LIKE '%s %s%%' AND activeAccount_flag='Y'" % (last.replace("'", "''"), first.replace("'", "''"))
    params = {'where': where, 'outFields': HCAD_FIELDS, 'returnGeometry': 'false', 'f': 'json',
              'resultRecordCount': MAX_NAME_HITS}
    url = HCAD_URL + '?' + urlencode(params)
    with opener(url, timeout=20) as response:
        payload = json.load(response)
    if pause:
        time.sleep(pause)
    hits = [f['attributes'] for f in payload.get('features', [])]
    if not hits:
        return 'no_tax_roll_name_match', []
    if len(hits) >= MAX_NAME_HITS:
        return 'name_too_common', []
    wanted = {' '.join(p for p in (last, first, middle) if p)}
    if middle:
        wanted.add(f'{last} {first} {middle[0]}')  # HCAD often keeps only the middle initial
    else:
        wanted.add(f'{last} {first}')
    exact = [h for h in hits if _norm(h.get('owner_name_1')) in wanted]
    if not exact:
        return 'partial_name_matches_only', []
    return 'exact_name_match_only', [dict(h, _source_url=url) for h in exact]

def to_lead(filing, track, note, parcel, today):
    street = ' '.join(str(p) for p in (parcel.get('site_str_num'), parcel.get('site_str_name'), parcel.get('site_str_sfx')) if p)
    city = (parcel.get('site_city') or 'HOUSTON').title()
    zip_code = str(parcel.get('site_zip') or '')[:5]
    state_class = parcel.get('state_class') or ''
    co_owners = [n for n in (parcel.get('owner_name_2'), parcel.get('owner_name_3')) if n]
    flags = ['decedent_to_parcel_match_is_name_only', 'personal_representative_authority_unverified',
             'current_title_unverified', 'occupancy_unverified']
    if co_owners:
        flags.append('additional_owner_on_tax_roll')
    if track in ('muniment_of_title', 'heirship_determination', 'small_estate_affidavit'):
        flags.append('heirs_or_devisees_may_all_need_to_sign')
    if track == 'dependent_administration':
        flags.append('court_order_of_sale_likely_required')
    return {
        'id': f"probate-{filing['case_number']}-{parcel['acct_num']}",
        'address': f'{street}, {city}, TX {zip_code}',
        'state': 'TX', 'county': 'Harris', 'zip': zip_code,
        'property_type': 'single_family_unverified' if state_class == 'A1' else f'hcad_class_{state_class or "unknown"}_unverified',
        'parcel_account': str(parcel['acct_num']),
        'sqft': None, 'asking_price': None,
        'seller_channel': 'probate_record_signal',
        'requires_acquisition': None,
        'source': {'url': CLERK_URL, 'observed_at': today.isoformat()},
        'probate_record': {
            'case_number': filing['case_number'], 'court': filing.get('court'), 'filed_at': filing.get('filed_at'),
            'case_status': filing.get('status'), 'case_type': filing.get('case_type'), 'subtype': filing.get('subtype'),
            'administration_track': track, 'track_note': note,
            'parcel_match': 'exact_name_match_only', 'review_flags': flags,
            'note': 'A probate filing and a tax-roll name match do not prove the decedent owned this parcel, '
                    'that letters issued, or that anyone is willing or authorized to sell.',
        },
        'parcel_research': {
            'account': str(parcel['acct_num']), 'tax_year': parcel.get('tax_year'), 'state_class': state_class,
            'appraised_value': parcel.get('total_appraised_val'), 'market_value': parcel.get('total_market_val'),
            'co_owner_count_on_roll': len(co_owners),
            'source': {'url': parcel.get('_source_url'), 'observed_at': today.isoformat()},
            'note': 'Appraised/market values are not ARV, equity or an offer basis.',
        },
        'assumptions': {}, 'checks': {}, 'comps': [],
    }

def fetch_filings(start, end, opener=None):
    """POST one date-range search to the County Clerk probate search and return parsed filings."""
    opener = opener or build_opener(HTTPCookieProcessor(CookieJar())).open
    with opener(Request(CLERK_URL, headers={'User-Agent': 'wholesale-deal-engine research'}), timeout=30) as r:
        form = r.read().decode('utf-8', 'replace')
    def hidden(name):
        m = re.search(r'name="%s"[^>]*value="([^"]*)"' % re.escape(name), form)
        return html.unescape(m.group(1)) if m else ''
    data = {k: hidden(k) for k in ('__VIEWSTATE', '__VIEWSTATEGENERATOR', '__EVENTVALIDATION')}
    data.update({'__VIEWSTATEENCRYPTED': '', P + 'txtFileNo': '', P + 'ddlCourt': 'All', P + 'DropDownListStatus': '-All',
                 P + 'txtFrom': start.strftime('%m/%d/%Y'), P + 'txtTo': end.strftime('%m/%d/%Y'),
                 P + 'btnSearchCase': 'Search', P + 'rblPartyType': 'Party'})
    request = Request(CLERK_URL, data=urlencode(data).encode(), headers={'User-Agent': 'wholesale-deal-engine research'})
    with opener(request, timeout=60) as r:
        return parse_filings(r.read().decode('utf-8', 'replace'))

def research(start, end, clerk_opener=None, hcad_opener=None, today=None, pause=0.5):
    """Run the probate lane day by day. Returns (leads, summary)."""
    from urllib.request import urlopen
    today, hcad_opener = today or date.today(), hcad_opener or urlopen
    if end < start or (end - start).days > 31:
        raise ValueError('date range must be 0-31 days, start <= end')
    leads, summary = [], {'window': [start.isoformat(), end.isoformat()], 'filings': 0, 'excluded_non_estate': 0,
                          'estates': 0, 'parcel_match': {}, 'leads': 0, 'by_track': {}}
    day = start
    while day <= end:
        for filing in fetch_filings(day, day, clerk_opener):
            summary['filings'] += 1
            track, note = classify(filing)
            if track is None:
                summary['excluded_non_estate'] += 1
                continue
            summary['estates'] += 1
            name = decedent_name(filing['style'])
            if not name:
                status, parcels = 'unparseable_name', []
            else:
                try:
                    status, parcels = match_parcels(name, hcad_opener, pause)
                except (OSError, ValueError) as error:
                    status, parcels = f'hcad_error: {error}'[:80], []
            summary['parcel_match'][status] = summary['parcel_match'].get(status, 0) + 1
            for parcel in parcels:
                leads.append(to_lead(filing, track, note, parcel, today))
                summary['by_track'][track] = summary['by_track'].get(track, 0) + 1
        day += timedelta(days=1)
    summary['leads'] = len(leads)
    return leads, summary

def main():
    p = argparse.ArgumentParser(description='Harris County probate research lane. Read-only; never contacts anyone.')
    p.add_argument('--from', dest='start', type=date.fromisoformat, default=date.today() - timedelta(days=7))
    p.add_argument('--to', dest='end', type=date.fromisoformat, default=date.today() - timedelta(days=1))
    p.add_argument('--output', type=Path, default=Path('data/probate-leads.json'))
    a = p.parse_args()
    leads, summary = research(a.start, a.end)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(json.dumps(leads, indent=2) + '\n')
    summary['output'] = str(a.output)
    print(json.dumps(summary))

if __name__ == '__main__':
    main()
