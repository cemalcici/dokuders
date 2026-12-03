# Showcase

🇹🇷 [Türkçe](../../tr/usage/showcase/)

The showcase (**Örnek kurslar**, `/vitrin`) is the only public part of an installation. It lists the courses the owner has published. Anyone can open them without signing in.

## Publish a course

1. Sign in and open the course page.
2. Click **Vitrine ekle** (add to showcase). A confirmation dialog explains that the title, goal and ready lessons become public.
3. Confirm.

To unpublish, click **Vitrinden çıkar** (remove from showcase). It takes effect immediately, without a dialog.

## What visitors see

- The course title, goal, module and lesson titles, glossary and next steps (deferred topics).
- Lessons that are ready, read-only.
- Quizzes are clickable: the server answers only whether the chosen option is correct and returns that option's explanation. It does not reveal the correct option, and nothing is stored.

Visitors do not see exercise answers, rubrics, adaptation notes, your profile or your learning paths. The showcase never calls a model, so visitors cannot spend your OpenRouter credit.

## Limits

Showcase requests share per-minute budgets in the app process: 600 reads and 120 quiz checks. Requests over the budget get `429`.

## Showcase API

The same data is available as JSON under the API prefix (empty locally, `/dokuders/_api` with `docker-compose.prod.yml`):

| Method and path | Result |
| --- | --- |
| `GET /showcase` | Published courses |
| `GET /showcase/{course_id}` | Goal, module and lesson titles, glossary, deferred topics |
| `GET /showcase/{course_id}/lessons/{lesson_id}` | A ready lesson without answers |
| `POST /showcase/{course_id}/lessons/{lesson_id}/quiz` | `{"block_index": 1, "option": 0}` → correctness and explanation of that option |

Block and option indexes start at 0.
