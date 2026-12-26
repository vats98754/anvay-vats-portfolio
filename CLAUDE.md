# Working on this repo

- Run `git pull` before reading or editing. Several sessions, on a laptop and in the cloud, change this site.
- `master` is the live site. Cloudflare publishes `public/` on every push. There is no build step.
- Work on `master`, or on a new branch made from it. Don't push to `claude/anvayvats-com`, `claude/plain-site`,
  `design` or `threejs`. They hold older versions of the site, and pushes there can trigger failed deploys.
- The homepage is `public/index.html` and stays short. The full list is `public/projects.html`.
- Plain, short text. Say only what the code or results show. Call a patch merged only after checking.
- Commit and push when a change is done, so the next session sees it. Commits don't credit AI tools.
- Vercel is switched off in `vercel.json`. It isn't used for this site.
