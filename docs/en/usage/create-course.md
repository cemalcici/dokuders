# Create a course

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/usage/create-course/)

Sign in at `/giris` with your `OWNER_KEY`, then open **Yeni kurs** (new course, `/yeni-kurs`). The interface is in Turkish; the labels below are given in Turkish with a translation.

## 1. Describe what you want

- **Ne oluşturalım?** (what shall we build?): choose **Tek kurs** (single course: one documentation source, one topic) or **Öğrenme rotası** (learning path: several tools or a broad goal).
- **Ne öğrenmek istiyorsun?** (what do you want to learn?): your goal in your own words, for example "I want to learn unit testing with PySpark".
- **Doküman kaynağı** (documentation source): optional. Leave it on **Otomatik seç** (choose automatically) and the agent picks a registered source.
- **Model**: the OpenRouter model for this course (see [Configuration](configuration.md#choosing-a-model)).

Optionally, paste a CV and click **Metinden beyanları çıkar** (extract statements from text), or upload a PDF (up to 2 MB and 20 pages) and click **PDF’den beyanları çıkar** (extract statements from PDF). Only a structured summary (roles, skills, tools) is kept, and it is treated as a claim, not as verified knowledge: it can shorten the interview but never raises mastery.

## 2. Grilling

The course agent asks at most 5 questions. Each has 2–4 options and a suggested answer with a one-line reason. Pick the suggestion, another option or type your own answer. The agent reads the documentation's table of contents while asking, so scope questions are based on pages that actually exist. If you refresh the page, the conversation continues where it stopped.

## 3. Scope report and curriculum

After the interview the design agent runs two specialists:

- **Scope report**: topics the documentation covers, each with the pages and headings it saw, and topics it does not cover ("not in the docs") with what was checked. Before approval only tables of contents and page headings are read; nothing is stored or embedded.
- **Curriculum**: at most 5 modules × 4 lessons, a glossary, and a "next steps" list. Every topic from the scope report is either in a module or in next steps with a reason.

Click **Onayla** (approve) or **Değişiklik iste** (request changes) and write what should change. One design run offers up to three proposals.

## 4. Lessons

After approval the pages of the approved modules are downloaded and embedded, and the first lesson is written in the background. **Kursa git** (go to course) opens the course page: scope, lessons, glossary and next steps. When you complete a lesson and its exercise has been evaluated, the next lesson is written automatically. You can also open any lesson and click **Dersi hazırla** (prepare lesson); if generation fails, click it again.

A lesson contains:

- **Explanation** blocks with links to their documentation pages.
- **Quiz** questions. The reason appears after you choose; the correct option is revealed only when you answer correctly.
- **Predict the output** code blocks: write your prediction, then the explanation opens. The evaluator compares your prediction with the explanation and marks it correct, partial or incorrect, with feedback. If evaluation fails, retry it. Code is never executed.
- An **exercise** with an open answer. The evaluator grades it against a rubric (correct, partial, incorrect) with feedback. If evaluation fails, retry it; your answer is kept.

The lesson is complete when every quiz is answered correctly and the exercise is submitted. Code predictions do not affect completion. **Önceki ders** (previous lesson) and **Sonraki ders** (next lesson) at the bottom of the page take you to the neighbouring lessons, across modules too.

## 5. Lesson chat

Every lesson has a chat (**Ders sohbeti**). Answers come from the course's pages, with source links. Until you submit the exercise the chat is in hint mode: it guides but does not give the solution. The server enforces this, not the prompt.

## 6. Your profile

**Seni nasıl tanıyorum** (how I know you, `/profil`) shows concept mastery computed from your quiz answers, code predictions and exercise answers, and the reflector's observations, each linked to the answers it is based on. Correct an observation or remove it; a removed observation stays removed. The next lesson reads this profile and records what it adapted in an adaptation note.

## 7. Learning paths

Choose **Öğrenme rotası** for goals such as "I know dbt; I want to run dbt on Spark". The path agent asks at most 3 questions and proposes 2–6 stages, each a normal single-source course with a reason for its position. Stages covered by a course you have completed, or by concepts your quiz and exercise results show you know, are skipped with that evidence as the reason; a claim alone does not skip a stage. Approve the path, then start each stage with **Başlat** (start). Your paths are listed under **Rotalarım** (`/rota`).

## Publish

To share a course, see [Showcase](showcase.md).

## Deleting

Click **Sil** (delete) in **Kurslarım** or on the course page and confirm. The course's lessons, progress and chats are deleted for good. Your learning log, which contains your questions and answers, and your profile stay. Remove a showcased course from the showcase first; while a job or chat answer is running in the course, wait for it to finish. If the course came from a learning path, its stage shows **Kurs silindi** (course deleted); **Yeniden oluştur** (recreate) opens a new course from scratch.

Learning paths can be deleted too, in **Rotalarım** or on the path page. Courses opened from the path are kept as independent courses.
