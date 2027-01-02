# New exam book: playbook

Subhu gives an exam name. Do all of this without asking him for more, unless the exam is ambiguous.

1. **Research.** Find the official syllabus (board website first), exam date, posts, pattern and weightage. Don't invent any of them. If there is no official syllabus, say so before building.
2. **Config.** Copy `books/mphw-2027.json` to `books/<exam-slug>.json` and change everything exam-specific:
   - `id` (also the product URL slug), `exam`, `book_tag`, `theme` (teal/red/blue/amber), `language`, optional `mcq_language` for exams that shouldn't use the default English + Hinglish questions
   - `chapters`: follow the official syllabus. Each has `title`, `focus` (comma-separated, becomes the topic list on the product page), `group`, `mock` (questions reserved for mocks). If `focus` contains instructions for Gemini, add `topics` (a clean list) for the product page
   - `split`: questions per mock for each `group`, from the official weightage (default 70/10/20). Reserve about 5-10% more than `split * mocks` in each group, because some questions fail verification
   - `product`: name, copy, FAQ, SEO fields, price (default 99, MRP 199), categories. Claim only what the book contains
3. **Push** to `main`.
4. **Run**: `gh api -X POST repos/TargetBankr/TBstudyportal/actions/workflows/book-full.yml/dispatches -f ref=main -f "inputs[book]=<exam-slug>"`
   Takes about an hour with 5 Gemini keys. If quota runs out, the daily run continues it.
5. **Confirm** the product row exists as `draft` with `has_file = true`, then tell Subhu: draft is in target1st.in/admin, with price and counts.
6. He reviews and taps Live. `seo-rebuild.yml` in the Target1st.in repo then creates the SEO page within about 2 hours.

Rules
- Every mock must have the full 100 questions. The builder fills any shortfall itself; `book-topup.yml` checks listed books daily.
- Never set a product live; that is his step. The builder never touches a non-draft product.
- This repo may be public: never commit generated chapters or PDFs, never print them in logs.
- Don't use admin's Gemini fill for topic breakdown on these products; the builder writes it from the chapters.
- To rebuild only a free preview: same dispatch plus `-F "inputs[demo_only]=true"`.
