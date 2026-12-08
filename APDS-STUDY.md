# APDS confirmed homework study mode

This branch replays the two PDF-confirmed assignments, Student Cohort Simulation and Titanic preprocessing/modeling, in 22 teaching steps. There are 51 recall cards. The replay targets commit bedae7b1fa56fcd12be56d571e04626f71caae36 of APSD_TAI_LAB on apds-confirmed-homeworks. Local CSV inputs stay available in the baseline. The code snapshots are instructional, not a claim of original development history.

Run:
```bash
npm ci
npm run build
node dist/cli.js init --manifest apds-homeworks.json --repo ../APDS_Homeworks
```

Optional verification: `node dist/cli.js verify --manifest apds-homeworks.json --repo ../APDS_Homeworks`.
