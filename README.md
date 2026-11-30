# Notion deadline alerts

Every 10 minutes, GitHub checks your Notion **Weekly To-Do**. If an item with a time like `[9:00 PM]` is **still unchecked** and due within the next hour, your phone gets a push notification through the free **ntfy** app. You get one notification per item. Checked items never notify.

It's free, uses no Claude usage, and keeps running when your Mac is off.

---

## Setup (about 15 minutes)

### 1. ntfy: the app that receives the notifications
1. Install **ntfy** on your phone (App Store / Google Play).
2. Tap **+** and subscribe to this topic: `hamin-todo-adff50c6cc17`
   *(Anyone who knows the topic name can read it, so keep it private.)*
3. Optional: to also get notifications on your Mac, open https://ntfy.sh/app in a browser, subscribe to the same topic, and allow browser notifications.

### 2. Notion: give the script read access
1. Go to https://www.notion.so/profile/integrations → **New integration**.
   - Name: `Deadline alerts` · Workspace: *Ha-Min Bae's Space* · Type: **Internal**.
   - Under **Capabilities**, **Read content** is the only one needed.
2. Copy the **Internal Integration Secret** (starts with `ntn_`). This is your `NOTION_TOKEN`.
3. In Notion, open the **Work** page → **•••** (top right) → **Connections** → add **Deadline alerts**.

### 3. GitHub: run it on a schedule
1. Create a free account at https://github.com if you don't have one.
2. Make a **new repository** (e.g. `notion-deadline-alerts`). Make it **Public**: scheduled runs are free and unlimited on public repos. Nothing private ends up in it, because your keys go into encrypted secrets and the saved state only contains scrambled codes, not assignment names.
3. Upload the files: **Add file → Upload files**, then drag in **the contents** of the `notion-deadline-alerts` folder: `notify.py`, `state.json`, `README.md`, and the `.github` folder.
   - If the `.github` folder doesn't upload, create the workflow file by hand instead: **Add file → Create new file**, name it `.github/workflows/notify.yml`, and paste in the contents of `notify.yml`.
4. Go to **Settings → Secrets and variables → Actions → New repository secret** and add three secrets:

   | Name | Value |
   |---|---|
   | `NOTION_TOKEN` | your `ntn_…` secret from step 2 |
   | `NOTION_DATABASE_ID` | `7bf663714dd4832d9b1c019a6d1f0a93` |
   | `NTFY_TOPIC` | `hamin-todo-adff50c6cc17` |

5. Open the **Actions** tab. If GitHub asks, click **"I understand my workflows, go ahead and enable them."**

### 4. Test it
1. **Actions → Notion deadline alerts → Run workflow** (leave "Send a test notification" ticked) → **Run workflow**.
2. Within about a minute your phone should get **"Test: Notion deadline alerts work"**, listing your unchecked deadlines for the next 24 hours.
3. For a real test, add a Notion item due about 50 minutes from now, e.g. `TEST [5:50 PM]`. Within 10–15 minutes you should get **"1 hour left: 1 unchecked."** If you check the item off first, nothing is sent.

---

## How it reads your list
- Day pages are named **Monday … Friday**. **Weekends** uses lines that say **Saturday** and **Sunday** to start each section.
- An item needs a time in brackets: `[9:00 PM]`, `[9:50 AM]`, `[11:59 PM]`. Items without a time are ignored.
- Indented sub-items under a class (e.g. `CSE 2407`) each count separately. If you check the parent, the whole group counts as done.
- Times are US Central.

## Good to know
- GitHub's timer can run **a few minutes late** when GitHub is busy. Alerts usually arrive 45–60 minutes before the deadline.
- GitHub pauses scheduled jobs in a repo with **no activity for 60 days**. The job saves a small file each time it sends an alert, which normally keeps it active. If alerts ever stop, open the Actions tab and re-enable the workflow.
- To change the lead time, edit the `"60"` default for `LEAD_MINUTES` in `notify.py`.
- To stop alerts: **Actions → Notion deadline alerts → ••• → Disable workflow**.
