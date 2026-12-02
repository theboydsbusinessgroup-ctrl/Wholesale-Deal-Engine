# Probate research lane (Harris County)

Free, official, read-only. Added 2026-12-01.

```bash
python -m wholesale.probate --from 2026-11-23 --to 2026-11-30 --output data/probate-leads.json
python -m wholesale data/probate-leads.json --enrich-hcad --output data/probate-screen.json
```

## What it does

1. Searches the [Harris County Clerk probate court search](https://www.cclerk.hctx.net/Applications/WebSearch/CourtSearch.aspx?CaseType=Probate) one filing day at a time (max 31-day window).
2. **Drops living-person matters**: will deposits/safekeeping (living testators), guardianships, mental-health and anything not styled "Estate of …, Deceased".
3. Classifies each estate's administration track from the index (independent administration, dependent administration, muniment of title, heirship, small estate affidavit).
4. Queries the HCAD GIS parcel layer for active accounts whose tax-roll owner is an **exact** full-name match for the decedent (middle initial accepted; "ESTATE OF" on the roll accepted). Partial matches, unparseable names and names with 25+ roll hits produce no parcel.
5. Writes engine leads with `seller_channel: probate_record_signal`. The screen **always** blocks these; dependent administrations get an extra court-order-of-sale blocker.

## First live run (2026-11-23 → 11-30)

| Stage | Count |
| --- | ---: |
| Probate filings indexed | 121 |
| Excluded living-person / non-estate | 17 |
| Decedent estates | 104 |
| No tax-roll name match | 43 |
| Partial name matches only (discarded) | 31 |
| Name too common (discarded) | 5 |
| Exact name match → parcel candidates | 30 leads from 25 estates |
| Screen result | 30 × REVIEW_REQUIRED, 0 owner-review |

Tracks: 28 independent administration, 1 muniment of title, 1 heirship. All 30 are HCAD class A1. Three show an additional owner on the roll (e.g., surviving spouse), which usually means that person also has to sign. Names and addresses stay in ignored `data/` only.

## Why every probate lead stays blocked

A probate filing plus a tax-roll name match establishes none of the following, and each must be verified before the lead can enter underwriting:

- **Ownership**: the decedent, not a different person with the same name, owns the parcel. Confirm via recorded deed and title.
- **Authority**: letters testamentary/administration have actually **issued** (an application is not letters). Muniment, heirship and small-estate tracks have no executor; every devisee/heir may need to sign. Dependent administration generally needs a court order of sale.
- **Willingness and a lawful channel**: the estate representative wants to sell, and contact complies with Texas and federal solicitation and telemarketing rules. Approach grieving families with care; no automated outreach exists in this engine.
- **Disclosure**: Texas requires a wholesaler to disclose in writing that it is marketing a contractual interest, not the property (Occupations Code §1101.0045 as amended 2023). Counsel confirms current requirements.
- **Economics**: HCAD appraised value is not ARV. Probate filings don't speak to condition, liens or occupancy.

This summary is research triage, not legal advice. A Texas real-estate/probate attorney and a title company review any matter before commitment.

## Not built (deliberately)

- Party/attorney/executor contact extraction. The case detail pages list them, but contact belongs to a human-approved, compliance-checked step.
- Paid probate feeds or Apify scrapers; the official portals are free and sufficient.
