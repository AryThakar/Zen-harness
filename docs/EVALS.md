# Evals

Every number about how well Zen works comes from here: runs on the real model (Qwen 4 35B-A3B, UD-Q4_K_S, on a Kaggle
notebook's two T4s, one slot of 168,448 tokens), graded by code - no model grades a model - with a 95% Wilson interval
on every rate. Each run's report, with every case's note, is in [`evals/results/`](../evals/results/).

```bash
python -m evals.run decisions|analysis|rag|rag_answers|speed|all [--repeats N] [--level low|high|max]
```

They run on the model the app is connected to (the Zen code in `model.env`).

## How to read the numbers

- **Small samples, wide intervals.** 5 runs of a case that all pass give 100% with an interval of 57-100%: "it does
  this most of the time", not "always". The intervals are the claim; the rates are the point estimates.
- **Synthetic data with a truth built in.** Each analysis job seeds its data (a real difference, a December peak, a
  driver of churn) so the grade checks the answer against what is actually true, not against another model's opinion.
- **Graders are code, and code can be wrong.** A failed case is read before it is believed. When a grader was wrong,
  it was fixed, the evidence is written beside the fix in the code, the suite was run again, and the fix is listed
  below. A fixture that was unrealistic was fixed the same way. Neither was done to turn a real failure into a pass:
  the forecast miss below stays a miss.

<!-- RESULTS -->
