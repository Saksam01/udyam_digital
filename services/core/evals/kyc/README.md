# KYC accuracy test

Generates synthetic applicants whose correct outcome is known, sends their documents through `kyc_service.verify_upload`
(the function real uploads use) and compares the results.

## Result

The same 240 applicants (869 documents), read by the original and the current version. Brackets are 95% confidence intervals.

| | Original | Current |
|---|---|---|
| Defective applicants wrongly approved | 1.9%, 2 of 108 (0.5-6.5%) | 0%, 0 of 108 (0-3.4%) |
| Genuine applicants wrongly rejected | 24.4%, 29 of 119 (17.5-32.8%) | 0%, 0 of 119 (0-3.1%) |
| Genuine applicants approved automatically | 37.0%, 44 of 119 (28.8-45.9%) | 84.9%, 101 of 119 (77.4-90.2%) |
| Fields read correctly | 86.7% | 95.7% |
| Fields read correctly on poor phone photos | 41.2% | 77.3% |
| Median time per applicant, 4-core laptop | 3.6 s | 4.4 s |

The other 13 applicants have a deliberately unreadable GST photo. Neither version approved any of them.
"Original" includes one fix without which it could not run on Windows (decoding Tesseract's output as UTF-8).
Full tables: [current](results/test.md), [original](results/test-original.md).

## What changed

1. **Page cleanup.** The old watermark removal cut holes in letters and turned shadows into specks. Lighting is now evened out
   first, then each pixel keeps its brightest colour channel, which fades coloured marks and leaves dark ink whole.
2. **Two readings.** If the first reading does not lead to an approval, the pages are read again with different cleanup.
   A rejection stands only if both readings agree and the reader was confident. Otherwise a person decides.
   When dates differ, the stricter one counts.
3. **Address numbers must match exactly.** "Unit 19" and "Unit 199" are 99% similar as text, so bills for another shop on
   the same street were being approved.
4. **Lookalike characters.** Slashed zeros, and capital I against small l, no longer count as differences.

## How it is kept honest

- The correct outcome comes from how an applicant is built, never from the rules under test.
- Practice (`dev`) and final (`test`) sets share no business. Changes were made on `dev` only, and `test` was run once per version.
- There are 16 kinds of defect, including hard ones: a bill for the shop next door, an owner with the same first name.
- About a fifth of applicants use poor photos: tilted, shaded, blurred, noisy and heavily compressed.

## Limits

- The pages follow this project's own specimen layouts. **Real government certificates will score differently.**
- Zero errors in about 100 cases means the true rate is probably under 3-4%, not that it is zero.
- Names and addresses may come from whichever of the two readings matches the registry or the other documents. That helps
  genuine customers, and could in principle help a near-identical forgery. None got through here.
- Defects are typed into the page. Edited images and forged stamps are not tested, and the app does not look for them.

## Run it

```bash
cd services/core
python -m pip install -r requirements-dev.txt
python -m evals.kyc.run --split dev --n 60      # a few minutes, use while changing the reader
python -m evals.kyc.run --split test --n 240    # about 20 minutes on 4 cores, once the changes are done
```

An interrupted run carries on where it stopped. `results/<split>.failures.txt` lists every misread field.
