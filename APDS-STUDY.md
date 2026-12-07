# APDS study mode

The existing replay contains **35 teaching steps**: Monthly Sales (1–18) and Titanic (19–35). Each explanation includes the original operation, rationale, parameter meanings, examples and caveats. The revision examples are not silently added to the original notebooks.

Use the Recall panel below each explanation. Choose This step or All homework, answer aloud, reveal the answer, then mark it Known or Review again. Missed/unseen cards come first; mastery is stored in this browser. Use the review filter to practice weak parameters. For independent recall, hide the code panel and reconstruct a code snippet before revealing it.

The original target and code_changes are unchanged. Saved Titanic metrics are not a newly trained run. The source's pre-split imputation, duplicated flags, missing Name, outlier treatment omissions, and contradictory evaluation prose are explicitly noted.

Run:

```sh
npm ci
npm run build
node dist/cli.js init --manifest apds-homeworks.json --repo ../APSD_TAI_LAB
```

Interactive examples appear at steps 7, 8, 15, 23–30 and 33: axes, growth, IQR, imputation, family features, encoding, split, scaling, sigmoid, KNN voting, evaluation and log compression. These use illustrative inputs unless explicitly labeled with the notebook's saved results.
