# AuditPulse User Manual
**Version 3.4 · December 2026 · For auditors and DM team leads**

> [Cover: AuditPulse + Virtual Employee logos, title, version, "Every audit, one steady pulse."]

---

## 1. What AuditPulse does

AuditPulse helps you run a digital marketing audit from start to finish in one place:

- Collect the client's details, assets and evidence
- Score each area of their marketing on a simple, fixed set of checks
- Write clear findings and a 30 / 60 / 90-day plan
- Share a branded report with the client, as a web link or a PDF

Every audit follows the same 9 steps, so reports look and read the same whichever team member writes them.

---

## 2. Signing in

1. Open **https://auditpulse.vestaging.in**
2. Enter your work email and password, then select **Sign in**.

> [Screenshot: 01-sign-in]

**Test account (for trying the app):**

| | |
|---|---|
| Email | admin@gmail.com |
| Password | admin@123456 |

This is a shared test account. Please don't use it for real client audits; ask for your own login.

After signing in you land on **Overview**: your audits in progress, completed audits and recent activity.

> [Screenshot: 02-overview]

---

## 3. Creating an audit

1. On **Overview**, select **Create an audit**.
2. **Client & scope:** enter the client's name, choose the **audit framework**, and add a short note on what prompted the audit (optional).
3. **Audit modules:** check the areas included. Each framework comes with its own set:

| Framework | Areas included |
|---|---|
| Complete digital marketing audit | All 8 areas |
| SEO audit | SEO, Website, Content |
| Paid media audit | Paid media, Measurement |
| Social media audit | Social, Content |

4. **Review & create:** check the summary and select **Create audit**.

> [Screenshots: 04-create-audit-1, -2, -3]

The new audit starts as a private draft. Nothing is shared with the client until you share it.

---

## 4. The 9 steps of an audit

Open an audit from **My audits**. The steps are listed on the left. Work through them in order. **Save changes** keeps your work, and **Save & continue** moves to the next step.

> [Screenshot: 11-stage-client-profile, with the step list highlighted]

### Step 1 · Client profile
Basic details (contact email, website, industry, category, framework) and the **business objective**, for example *"Increase online appointment bookings from organic search by 35% in 6 months."*

**Scope & Method (required):** these appear on page 3 of the report.
- **Target markets:** e.g. *UK (London, Surrey)*
- **Date range analysed:** start and end date
- **Data sources & tools:** tick the tools used, and type any others (e.g. *Hotjar*)

You can't save this step until all three are filled in.

### Step 2 · Audit team
Who created the audit and their reporting manager. This is for the record only; **no approval step is needed in the app**.

### Step 3 · Client assets
The client's website, sitemap, social profiles and **competitors** (name, website and a short comparison note). Competitors added here appear in the report's "Competitors Reviewed" table.

**Tip:** spell competitor names the same way everywhere (e.g. *ValueCoders*, not sometimes *Value Coders*).

### Step 4 · Assessment
The heart of the audit. Each area opens to show:

**Score checks:** every area has 5 checks. Mark each one **Pass**, **Partly** or **Fail**.

| Result | Points |
|---|---|
| Pass | 20 |
| Partly | 10 |
| Fail | 0 |

The 5 checks add up to a score out of 100, worked out for you as you tick.

> [Screenshot: area expanded with the 5 checks and the score]

**The 69 cap:** if an area has an open **High** or **Critical** finding, its score can't go above 69, so it can't show as "Good" while a serious problem is still open. The app shows "(capped)" next to the score.

**What the scores mean:**

| Score | Rating | Meaning |
|---|---|---|
| 70+ | Good | The basics work and only small fixes are left |
| 40–69 | Needs work | Clear gaps that are costing traffic or leads |
| Under 40 | Weak | Core basics are missing |

The overall score is the average of the scored areas.

**For each area, also add:**
- **Assessment notes:** a one or two-line summary of what you found
- **Benchmark notes:** the source or comparison, e.g. *"PageSpeed Insights: mobile LCP 4.1s against a 2.5s target"*
- **Evidence:** select **Add evidence** for a link, file or screenshot. Required areas need at least one before you can **Save & mark complete**.

**Not covered in this audit:** if you didn't review an area (e.g. no paid campaigns were running), tick **Not covered in this audit** and write a one-line reason. It then appears only in the report's scorecard with that reason, and stays out of the cover, the overall score and the area count.

**Older audits:** audits scored before version 3.4 keep their typed score until all 5 checks are ticked.

**Search data (optional):** under the areas you can add the technical crawl summary, backlinks and keyword figures. Each section appears in the report only when it's filled in.

### Step 5 · Findings
Each finding is one problem the client should fix. Select **Add a finding** and fill in:

| Field | Example (Brightwell) |
|---|---|
| Title | Slow mobile pages |
| Area | Website & experience |
| Priority | High |
| The problem | Mobile LCP is 4.1s. |
| Evidence | PageSpeed Insights report. |
| Business impact | Visitors leave before booking. |
| Why it matters | Most visits are on mobile. |
| Recommended action | Compress images and enable caching. |
| Suggested owner | Mritunjay Kumar |

**Priority guide:** **Critical** means fix now, **High** fix in the first 30 days, **Medium** this quarter, **Low** when there's time.

**Tip:** if an area's notes mention a gap, log it as a finding. Gaps that aren't findings never reach the roadmap.

> [Screenshot: 15-stage-findings, one finding card]

### Step 6 · Roadmap
**KPI targets:** what will be measured.

| Field | Example |
|---|---|
| Metric | Organic bookings |
| Baseline (today) | 120 |
| Target | 162 |
| Unit | Bookings per month |
| Direction | **Higher is better**. Choose **Lower is better** for things like page speed or cost per lead. |
| Deadline | Due in 30, 60 or 90 days |

**Actions:** what will be done, in three phases: **Days 1–30**, **Days 31–60** and **Days 61–90**. Each action needs an **owner** and an **expected outcome**. Link it to the target it works towards with **Linked target**.

**Generate from findings** turns your findings into draft actions you can then edit.

> [Screenshot: 16-stage-roadmap]

### Step 7 · Final report
**Check before sharing:** a yellow box lists anything worth fixing before the client sees the report. These are reminders only; you can still save and share. Select the step name next to an item to go straight there. The app checks for:
1. A target that's below today's figure when higher is better, or above it when lower is better
2. An area with findings but no score
3. An area scored below 70 with no findings
4. Empty Scope & Method fields
5. A roadmap action with no owner or expected outcome
6. An action planned after its linked target's deadline
7. An area marked "not covered" with no reason

> [Screenshot: Check before sharing box]

**Website images:** **Capture website images** takes screenshots of the client's site for the report.

**Version history: important.** The report always shows the **last saved version**, not your latest edits.
- When the audit is ready, select **Save as V1.0**.
- After any later change, save again: **minor** (V1.1, V1.2) for corrections, **major** (V2.0) for a big revision.
- If a change doesn't show in the report, you haven't saved a new version yet.

**View report** opens the web report; **Download PDF** downloads it.

> [Screenshot: Version history]

### Step 8 · Client delivery
Schedule the findings call (presenter, date, meeting link, agenda) and manage the client link:
- **Open client link:** creates the short report link (`/audit/XXXXXXXX`)
- **Copy link:** to paste into your email to the client
- **Revoke access:** turns the link off immediately

**Launch live presentation** opens a clean, client-facing view for the call.

### Step 9 · Follow-up
Record the consultation date, the team and hours needed, choose an implementation package, and add proposal notes. Select **Save proposal**, then **Mark deal won** when the client signs. This only tracks the pipeline; it doesn't create a contract.

---

## 5. The client report

The web report and the PDF hold the same content:

| Section | What it shows |
|---|---|
| Cover | Client, website, date, version |
| Top opportunities | The 3 biggest gaps |
| Scope & Method | Markets, tools, date range, areas covered and not covered, how scores work |
| One page per area | Score, notes, benchmark, the 5 checks, findings, screenshots |
| Search data | Crawl, backlinks, keywords (only when filled in) |
| Scorecard | Every area's score and rating |
| Roadmap | Actions by phase, with owners, and the KPI targets |
| Talk to us | Virtual Employee sales contacts |

> [Screenshots: web report top, PDF page 3, PDF area page]

---

## 6. Quick answers

**My change doesn't show in the report.** Save a new version in Final report (e.g. V1.1), then open the report again.

**Where do I type the score?** You don't: tick the 5 checks and the app works it out. A typed score box only appears for older audits, until their 5 checks are ticked.

**The score says "capped".** The area has an open High or Critical finding. Fix it, or mark the finding Done, and the score goes back to the checks total.

**I can't mark an area complete.** Required areas need at least one evidence item first.

**I can't save the Client profile.** Fill in all three Scope & Method fields: target markets, date range and at least one tool.

**What's new in each version?** Open the account menu (your name, bottom left) and select **What's new**.

---

## 7. Need a hand?

Select **Need a hand?** at the bottom of the menu, or email **sudhiryadav1@virtualemployee.com**.

*AuditPulse is a product of Virtual Employee · virtualemployee.com*
