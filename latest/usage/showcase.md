# Showcase

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/usage/showcase/)

The showcase (**Örnek kurslar**, `/vitrin`) is the only place where visitors can read your courses. It lists the courses the owner has published. Anyone can open them without signing in.

## Publish a course

1. Sign in and open the course page.
2. Click **Vitrine ekle** (add to showcase). A confirmation dialog explains that the title, goal and ready lessons become public.
3. Confirm.

To unpublish, click **Vitrinden çıkar** (remove from showcase). It takes effect immediately, without a dialog.

## What visitors see

- The course title, goal, module and lesson titles, glossary and next steps (deferred topics).
- Lessons that are ready, read-only.
- Quizzes as solved examples: the correct option is marked and every option's explanation is shown. Quizzes are not clickable; the showcase has no interaction and stores nothing.

Visitors do not see code explanations, exercise answers, rubrics, adaptation notes, your profile or your learning paths. The showcase never calls a model, so visitors cannot spend your OpenRouter credit.

## Limits

Showcase reads share a per-minute budget of 600 in the app process. Requests over the budget get `429`.

## Showcase API

The same data is available as JSON under the API prefix (empty locally, `/dokuders/_api` with `docker-compose.prod.yml`):

| Method and path | Result |
| --- | --- |
| `GET /showcase` | Published courses |
| `GET /showcase/{course_id}` | Goal, module and lesson titles, glossary, deferred topics |
| `GET /showcase/{course_id}/lessons/{lesson_id}` | A ready lesson; quizzes include `correct_option` and option explanations, code explanations and rubrics are removed |

Block and option indexes start at 0.
