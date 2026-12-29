# KYC accuracy: test set, current version

240 synthetic applicants, 869 documents. Read with tesseract v5.4.0.20240606.

Synthetic pages in the project's own specimen layouts. These numbers do not describe real government certificates.

## Decisions

| Measure | Result |
|---|---|
| Defective applicants wrongly approved (false approval) | 0.0% (0/108, 95% CI 0.0-3.4%) |
| Genuine applicants wrongly rejected (false rejection) | 0.0% (0/119, 95% CI 0.0-3.1%) |
| Genuine applicants approved automatically | 84.9% (101/119, 95% CI 77.4-90.2%) |
| Genuine applicants sent to a person | 15.1% (18/119, 95% CI 9.8-22.6%) |
| Genuine applicants asked to retake a photo | 0.0% (0/119, 95% CI 0.0-3.1%) |
| Deliberately unreadable GST photo, wrongly approved | 0.0% (0/13, 95% CI 0.0-22.8%) |

## Fields read correctly

| Group | Correct |
|---|---|
| All fields | 95.7% (3281/3429, 95% CI 95.0-96.3%) |
| scan | 98.9% (1020/1031, 95% CI 98.1-99.4%) |
| phone | 99.2% (1587/1600, 95% CI 98.6-99.5%) |
| poor_phone | 77.3% (415/537, 95% CI 73.6-80.6%) |
| sideways | 99.2% (259/261, 95% CI 97.2-99.8%) |

| Document | Field | Correct |
|---|---|---|
| gst | gstin | 89.9% (204/227, 95% CI 85.3-93.2%) |
| gst | legal_name | 94.3% (214/227, 95% CI 90.4-96.6%) |
| gst | trade_name | 95.2% (216/227, 95% CI 91.5-97.3%) |
| gst | constitution | 95.6% (217/227, 95% CI 92.1-97.6%) |
| gst | address | 92.5% (210/227, 95% CI 88.3-95.3%) |
| gst | date_of_liability | 99.1% (225/227, 95% CI 96.8-99.8%) |
| gst | gstin (before repair) | 45.8% (104/227, 95% CI 39.5-52.3%) |
| sig | name | 92.1% (209/227, 95% CI 87.8-94.9%) |
| sig | business | 94.7% (215/227, 95% CI 91.0-97.0%) |
| sig | valid_till | 99.6% (226/227, 95% CI 97.5-99.9%) |
| bill | billed_to | 98.2% (223/227, 95% CI 95.6-99.3%) |
| bill | address | 90.3% (205/227, 95% CI 85.8-93.5%) |
| bill | bill_date | 99.1% (225/227, 95% CI 96.8-99.8%) |
| udyam | udyam_number | 95.0% (134/141, 95% CI 90.1-97.6%) |
| udyam | enterprise_name | 100.0% (141/141, 95% CI 97.3-100.0%) |
| udyam | city | 97.9% (138/141, 95% CI 93.9-99.3%) |
| udyam | state | 97.9% (138/141, 95% CI 93.9-99.3%) |
| udyam | date_of_registration | 100.0% (141/141, 95% CI 97.3-100.0%) |

## Genuine applicants by photo type

| Photo | Approved | To a person | Retake | Rejected |
|---|---|---|---|---|
| scan | 34 | 4 | 0 | 0 |
| phone | 49 | 0 | 0 | 0 |
| poor_phone | 10 | 13 | 0 | 0 |
| sideways | 8 | 1 | 0 | 0 |

## Defects

"Rules alone" is the verdict when every field is read perfectly.

| Defect | Should be | Cases | Rejected | To a person | Retake | Wrongly approved | Approved by rules alone |
|---|---|---|---|---|---|---|---|
| expired_id | REJECT | 8 | 7 | 1 | 0 | 0 | 0 |
| old_bill | REJECT | 9 | 8 | 0 | 1 | 0 | 0 |
| future_bill | REJECT | 6 | 6 | 0 | 0 | 0 | 0 |
| inactive_gstin | REJECT | 8 | 5 | 3 | 0 | 0 | 0 |
| unregistered_gstin | REJECT | 7 | 2 | 5 | 0 | 0 | 0 |
| altered_gstin | REJECT | 7 | 4 | 3 | 0 | 0 | 0 |
| wrong_owner | REJECT | 6 | 3 | 3 | 0 | 0 | 0 |
| edited_trade_name | REJECT | 8 | 7 | 1 | 0 | 0 | 0 |
| other_business_docs | REJECT | 3 | 3 | 0 | 0 | 0 | 0 |
| wrong_city | REJECT | 7 | 5 | 1 | 1 | 0 | 0 |
| unregistered_udyam | REJECT | 5 | 2 | 3 | 0 | 0 | 0 |
| similar_owner | REVIEW | 7 | 7 | 0 | 0 | 0 | 0 |
| similar_business_bill | REVIEW | 6 | 0 | 6 | 0 | 0 | 0 |
| other_business_id | REVIEW | 7 | 0 | 7 | 0 | 0 | 0 |
| bill_other_unit | REVIEW | 8 | 1 | 7 | 0 | 0 | 0 |
| bill_other_street | REVIEW | 6 | 0 | 6 | 0 | 0 | 0 |

