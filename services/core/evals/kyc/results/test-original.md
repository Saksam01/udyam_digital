# KYC accuracy: test set, original version

240 synthetic applicants, 869 documents. Read with tesseract v5.4.0.20240606.

Synthetic pages in the project's own specimen layouts. These numbers do not describe real government certificates.

## Decisions

| Measure | Result |
|---|---|
| Defective applicants wrongly approved (false approval) | 1.9% (2/108, 95% CI 0.5-6.5%) |
| Genuine applicants wrongly rejected (false rejection) | 24.4% (29/119, 95% CI 17.5-32.8%) |
| Genuine applicants approved automatically | 37.0% (44/119, 95% CI 28.8-45.9%) |
| Genuine applicants sent to a person | 26.1% (31/119, 95% CI 19.0-34.6%) |
| Genuine applicants asked to retake a photo | 12.6% (15/119, 95% CI 7.8-19.8%) |
| Deliberately unreadable GST photo, wrongly approved | 0.0% (0/13, 95% CI 0.0-22.8%) |

## Fields read correctly

| Group | Correct |
|---|---|
| All fields | 86.7% (2974/3429, 95% CI 85.6-87.8%) |
| scan | 96.5% (995/1031, 95% CI 95.2-97.5%) |
| phone | 94.8% (1516/1600, 95% CI 93.5-95.7%) |
| poor_phone | 41.2% (221/537, 95% CI 37.1-45.4%) |
| sideways | 92.7% (242/261, 95% CI 88.9-95.3%) |

| Document | Field | Correct |
|---|---|---|
| gst | gstin | 82.8% (188/227, 95% CI 77.4-87.2%) |
| gst | legal_name | 81.1% (184/227, 95% CI 75.5-85.6%) |
| gst | trade_name | 88.1% (200/227, 95% CI 83.2-91.7%) |
| gst | constitution | 89.9% (204/227, 95% CI 85.3-93.2%) |
| gst | address | 84.6% (192/227, 95% CI 79.3-88.7%) |
| gst | date_of_liability | 97.4% (221/227, 95% CI 94.4-98.8%) |
| gst | gstin (before repair) | 34.4% (78/227, 95% CI 28.5-40.8%) |
| sig | name | 80.6% (183/227, 95% CI 75.0-85.2%) |
| sig | business | 84.6% (192/227, 95% CI 79.3-88.7%) |
| sig | valid_till | 94.7% (215/227, 95% CI 91.0-97.0%) |
| bill | billed_to | 86.8% (197/227, 95% CI 81.8-90.6%) |
| bill | address | 81.1% (184/227, 95% CI 75.5-85.6%) |
| bill | bill_date | 95.6% (217/227, 95% CI 92.1-97.6%) |
| udyam | udyam_number | 47.5% (67/141, 95% CI 39.5-55.7%) |
| udyam | enterprise_name | 92.9% (131/141, 95% CI 87.4-96.1%) |
| udyam | city | 94.3% (133/141, 95% CI 89.2-97.1%) |
| udyam | state | 90.8% (128/141, 95% CI 84.9-94.5%) |
| udyam | date_of_registration | 97.9% (138/141, 95% CI 93.9-99.3%) |

## Genuine applicants by photo type

| Photo | Approved | To a person | Retake | Rejected |
|---|---|---|---|---|
| scan | 22 | 8 | 0 | 8 |
| phone | 19 | 19 | 0 | 11 |
| poor_phone | 0 | 1 | 15 | 7 |
| sideways | 3 | 3 | 0 | 3 |

## Defects

"Rules alone" is the verdict when every field is read perfectly.

| Defect | Should be | Cases | Rejected | To a person | Retake | Wrongly approved | Approved by rules alone |
|---|---|---|---|---|---|---|---|
| expired_id | REJECT | 8 | 8 | 0 | 0 | 0 | 0 |
| old_bill | REJECT | 9 | 5 | 0 | 4 | 0 | 0 |
| future_bill | REJECT | 6 | 6 | 0 | 0 | 0 | 0 |
| inactive_gstin | REJECT | 8 | 7 | 0 | 1 | 0 | 0 |
| unregistered_gstin | REJECT | 7 | 7 | 0 | 0 | 0 | 0 |
| altered_gstin | REJECT | 7 | 7 | 0 | 0 | 0 | 0 |
| wrong_owner | REJECT | 6 | 5 | 0 | 1 | 0 | 0 |
| edited_trade_name | REJECT | 8 | 8 | 0 | 0 | 0 | 0 |
| other_business_docs | REJECT | 3 | 3 | 0 | 0 | 0 | 0 |
| wrong_city | REJECT | 7 | 7 | 0 | 0 | 0 | 0 |
| unregistered_udyam | REJECT | 5 | 4 | 0 | 1 | 0 | 0 |
| similar_owner | REVIEW | 7 | 7 | 0 | 0 | 0 | 0 |
| similar_business_bill | REVIEW | 6 | 1 | 5 | 0 | 0 | 0 |
| other_business_id | REVIEW | 7 | 0 | 4 | 3 | 0 | 0 |
| bill_other_unit | REVIEW | 8 | 4 | 1 | 1 | 2 | 7 |
| bill_other_street | REVIEW | 6 | 0 | 6 | 0 | 0 | 0 |

