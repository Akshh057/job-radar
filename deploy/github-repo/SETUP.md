# Launch the Auto-Updating GitHub Hidden Jobs Repo (2-Minute Setup)

This folder contains everything needed for a standalone public GitHub repository (for example `Akshh057/hidden-tech-jobs-2026`) that updates itself every 2 hours on GitHub's free runners using `https://hiringsonar.com/api/hidden-jobs.json`.

## Steps

1. Create a new **public** GitHub repository named `hidden-tech-jobs-2026` (add topics: `jobs`, `internships`, `software-engineering`, `tech-jobs`, `india-jobs`, `remote-jobs`, `hiring`).
2. Copy `update_readme.py` and `.github/workflows/update.yml` from this folder into the new repo and push to `main`:
   ```bash
   mkdir -p /tmp/hidden-tech-jobs-2026
   cp -R deploy/github-repo/update_readme.py deploy/github-repo/.github /tmp/hidden-tech-jobs-2026/
   cd /tmp/hidden-tech-jobs-2026
   git init -b main
   python3 update_readme.py
   git add . && git commit -m "Initial hidden tech jobs feed"
   git remote add origin https://github.com/Akshh057/hidden-tech-jobs-2026.git
   git push -u origin main
   ```
3. Open the **Actions** tab on GitHub and click **Run workflow** once to confirm it runs cleanly. After that, GitHub updates `README.md` every 2 hours automatically.
