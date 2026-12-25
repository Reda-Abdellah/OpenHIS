# MPI Matching Benchmark

Accuracy benchmark for the deterministic patient matcher
(`services/mpi/matcher.py`), measured over a labelled synthetic corpus.
The executable source of truth is
[`tests/benchmarks/test_mpi_matching_bench.py`](../../tests/benchmarks/test_mpi_matching_bench.py);
this document records the methodology and the measured baseline. Keep both in
sync when either changes.

```bash
# Run the benchmark and see the report table
pytest tests/benchmarks -q -s
```

The suite needs no database, no Docker and no network; it scores 260 pairs in
well under a second.

## Why this exists

The matcher's score weights (firstname 0.25, lastname 0.35, birthdate 0.30,
sex 0.10, capped at 0.99 without an MRN match) and the operating threshold
(`MATCH_THRESHOLD = 0.75`, raised from 0.70 in T-16) were tuned by hand.
This benchmark turns that tuning into numbers — precision / recall / F1 at
0.70, 0.75 and 0.80 — and gates CI with a regression floor at 0.75 so a
future matcher change that silently degrades matching fails a test instead of
flooding the duplicate-review queue (or worse, merging strangers).

The benchmark only **measures** the matcher; it never tunes it. All calls go
through `matcher.compute_match_score` — never through `jellyfish` directly.

## Corpus methodology

260 hand-labelled pairs, 130 positives (`same_person=True`) and 130 negatives.
Every record carries exactly the fields `compute_match_score` consumes —
`firstname`, `lastname`, `birthdate`, `sex` — with `id=None` and `mrn=None` on
all records, because any shared id/MRN short-circuits the score to 1.0 and
would bypass the fuzzy logic under test.

### Positives (130)

| Category | n | Design | Measured score range |
|---|---|---|---|
| `diacritics` | 34 | French/accented spelling variants — René/Rene, Hélène/Helene, François/Francois, Aïcha/Aicha, Béchir/Bechir, Müller/Muller, Nguyễn/Nguyen, and letters without NFKD decomposition Lebœuf/Leboeuf, Sørensen/Sorensen, Strauß/Strauss, Łukasz/Lukasz — with all other fields identical. `_norm` transliterates diacritics, so these are exact after normalisation. | 0.99 (all) |
| `translit` | 35 | Arabic-name transliteration variants: Mohamed/Mohammed/Muhammad/Mohammad, Fatima/Fatma, Hocine/Houcine, Mustapha/Mostafa, Youssef/Yusuf, Meriem/Maryam; particle spacing/hyphenation Benali/Ben Ali/Ben-Ali, El Amrani/Elamrani, Al Idrissi/El Idrissi, Bou Azizi/Bouazizi, Abd El Kader/Abdelkader. Space/hyphen variants normalise to identical strings; spelling variants ride Jaro-Winkler or the Metaphone floor (0.85). One name field varies per pair. | 0.9167 – 0.99 |
| `typo` | 25 | Single-character edits and transpositions: Laurent/Laurnet, Dupont/Dupond, Catherine/Katherine, Antoine/Antione, Élise/Elsie, Leclerc/Leclercq. | 0.975 – 0.99 |
| `partial` | 10 | Same person with one weak field. 4 pairs missing `sex` (score 0.90); 3 pairs missing `birthdate` (score exactly 0.70 → false negatives at 0.75/0.80 — the recall ceiling); 3 nickname-grade firstnames with missing sex (Madeleine/Léna 0.7518, Joséphine/Fifine 0.7750, Élisabeth/Babette 0.8058 — the first two are FN at 0.80). | 0.70 – 0.90 |
| `arabic` | 26 | Names in Arabic script (DEF-024). 18 pairs are two accepted spellings of one name — hamza أحمد/احمد, alef maksura هدى/هدي, ta marbuta فاطمة/فاطمه, vowel marks, tatweel, Persian letters, spacing بن علي/بنعلي — or a mix of them, and are exact after normalisation; 6 are edits (ياسين/يسين, لحلو/الحلو); one misses `sex`, one misses `birthdate` (score exactly 0.70, FN at 0.75). | 0.70 – 0.99 |

### Negatives (130)

| Category | n | Design | Measured score range |
|---|---|---|---|
| `easy` | 60 | Different firstname, lastname, birthdate and sex. | 0.00 – 0.39 |
| `shared-dob` | 25 | Different people who share **birthdate and sex** (worth 0.40 on their own) but have dissimilar names — the false-positive trap that motivated raising the threshold from 0.70 (T-16). Eleven pairs are calibrated into [0.70, 0.75): FPs at the old threshold, clean at 0.75. None reaches 0.75. | 0.40 – 0.7474 |
| `twins` | 15 | **Known-FP probes**: same lastname + birthdate + sex, different firstname (e.g. Yacine/Karim Benali) — the twin-siblings case. Lastname+dob+sex alone score 0.75, so any firstname similarity pushes these past 0.80. All 15 are false positives at every threshold, including 0.80. This is a documented matcher weakness, not a corpus bug; the precision floors budget for all 15. | 0.868 – 0.9625 |
| `ar-easy` | 10 | `easy`, in Arabic script. | 0.00 – 0.3745 |
| `ar-shared-dob` | 14 | `shared-dob`, in Arabic script. Not adjusted after scoring: 2 of the 14 are flagged at 0.75, one being a deliberate probe of the article "ال" (see Limitations). | 0.40 – 0.8461 |
| `ar-twins` | 6 | `twins`, in Arabic script: known false positives at every threshold, for the same reason. | 0.8708 – 0.9833 |

### Labelling judgement calls

- **Hassan/Hossein** (and similar lookalike given names): labelled
  `same_person=False`. Hasan and Hossein/Husayn are distinct given names —
  famously, brothers' names — not transliteration variants of one name, unlike
  Mohamed/Muhammad which is a single name (محمد) romanised differently.
  Measured consequence: Metaphone pins their similarity at the 0.85 floor, so
  with a shared birthdate+sex the pair exceeds 0.75 for *any* lastname pair.
  They therefore live in the `twins` known-FP category (Hassan/Hossein
  Cherigui) rather than `shared-dob`, which must stay FP-free at 0.75.
- **Fatima/Fatma, Meriem/Maryam, Mohamed/Mohammed/Muhammad**: labelled
  `same_person=True` — common romanisation variants of the same Arabic name,
  routinely seen for the same patient across documents.
- **Yasmina/Yamina-style near-identical different names** were deliberately
  kept out of `shared-dob` (they score like twins and would break the
  category's "clean at 0.75" invariant); the twin category covers that
  failure mode explicitly.

## Measured baseline — 2026-12-25

`jellyfish` 1.x, `MPI_MATCH_THRESHOLD` unset (default 0.75).

| Threshold | TP | FP | FN | TN | Precision | Recall | F1 |
|---|---|---|---|---|---|---|---|
| 0.70 | 130 | 37 | 0 | 93 | 0.7784 | 1.0000 | 0.8754 |
| **0.75** | **126** | **23** | **4** | **107** | **0.8456** | **0.9692** | **0.9032** |
| 0.80 | 124 | 22 | 6 | 108 | 0.8493 | 0.9538 | 0.8986 |

The previous baseline (2026-06-12: precision 0.8661, recall 0.9700 at 0.75) was
measured on 200 pairs without Arabic script. On those same categories the
matcher has not lost anything; the new pairs account for the difference. Before
DEF-024 the `arabic` category had a recall of 0.

Per-category recall (positives) / FP-rate (negatives):

| Category | n | @0.70 | @0.75 | @0.80 |
|---|---|---|---|---|
| diacritics | 34 | 1.00 | 1.00 | 1.00 |
| translit | 35 | 1.00 | 1.00 | 1.00 |
| typo | 25 | 1.00 | 1.00 | 1.00 |
| partial | 10 | 1.00 | 0.70 | 0.50 |
| arabic | 26 | 1.00 | 0.96 | 0.96 |
| easy | 60 | 0.00 | 0.00 | 0.00 |
| shared-dob | 25 | 0.44 | 0.00 | 0.00 |
| twins | 15 | 1.00 | 1.00 | 1.00 |
| ar-easy | 10 | 0.00 | 0.00 | 0.00 |
| ar-shared-dob | 14 | 0.36 | 0.14 | 0.07 |
| ar-twins | 6 | 1.00 | 1.00 | 1.00 |

Reading the table:

- **0.75 dominates 0.70 on this corpus**: moving 0.70 → 0.75 trades 3 recall
  points (the missing-birthdate pairs) for 14 fewer shared-dob false
  positives — exactly the T-16 rationale, now measured.
- **0.80 buys nothing**: it removes a single FP out of 23 — the twin probes
  survive it — while recall drops another 1.5 points. There is no reason
  to raise the threshold further with the current weights.
- **21 of the 23 false positives at the operating threshold are twins** (same
  lastname + dob + sex); the other 2 are `ar-shared-dob` pairs. Improving on
  the twins requires a matcher change (e.g. penalising firstname
  *dissimilarity* instead of only rewarding similarity), not a threshold change.
- **All 4 false negatives at 0.75 are records missing a birthdate** — exact
  names + sex alone top out at 0.70. Data completeness upstream matters more
  than fuzzy-matching cleverness here.

## CI regression gate

`test_regression_floor_at_match_threshold` asserts, at the configured
`MATCH_THRESHOLD` (and asserts that it is still 0.75, so a silent env/default
drift also fails):

| Metric @0.75 | Measured | Floor |
|---|---|---|
| Precision | 0.8456 | **>= 0.84** |
| Recall | 0.9692 | **>= 0.95** |

plus monotonicity sanity (`precision@0.80 >= precision@0.70` and
`recall@0.70 >= recall@0.80`), and `test_threshold_ordering_documented`
asserts the shared-dob category is FP-free at 0.75 but not at 0.70.

If a matcher change trips a floor, that is the benchmark working as intended:
either fix the regression, or — if the change is a deliberate trade-off —
re-measure, update the floors *and* this document in the same commit, and say
so in the commit message.

If a matcher improvement makes the `twins` probes stop flagging (per-category
FP-rate drops below 1.00), precision will rise well above the floor:
re-calibrate the floors upward and update the baseline table here.

## Limitations

### Arabic script

- **No transliteration.** "محمد" and "Mohamed" score 0 on the name: a patient
  registered once in each script is not proposed as a duplicate.
- **Short names share letters.** Without written vowels names are shorter, so
  unrelated ones look closer: خديجة زروالي / سمية بنعلي with the same birthdate
  and sex scores 0.7606.
- **The article "ال" is a shared prefix**, which Jaro-Winkler rewards: التازي
  and الفاسي are 0.80 similar. عائشة التازي / رقية الفاسي scores 0.8461.
  Dropping the article would be a deliberate matcher change, to be measured
  here: it also begins names it is not an article of (إلياس, إلهام).

These pairs reach the review queue; nothing is merged without a decision.

### Twin siblings

Same lastname + birthdate + sex scores 0.75 before any firstname signal —
the 21 `twins` and `ar-twins` probes are false positives at every threshold (see the
baseline table). This is a weights problem, not a threshold problem; it is
budgeted into the precision floors and documented in ADR-0006.
