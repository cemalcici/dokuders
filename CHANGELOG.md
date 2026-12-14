# Changelog

## [0.18.0](https://github.com/cemalcici/dokuders/compare/v0.17.0...v0.18.0) (2026-12-14)


### Features

* add owner course list and fix issues from the live end-to-end test ([469da39](https://github.com/cemalcici/dokuders/commit/469da3902385b79c366fa5761f6d5d207b980d98))
* **lessons:** evaluate code predictions and link neighbouring lessons ([3707102](https://github.com/cemalcici/dokuders/commit/3707102d01d3569fbab1c963b7adc79d7e9c4af8))
* let the owner delete a course ([6413688](https://github.com/cemalcici/dokuders/commit/64136885da8c28020a37c8126ddf66cbf99a4a0b))
* let the owner delete learning paths and mark deleted stages ([50b5cca](https://github.com/cemalcici/dokuders/commit/50b5cca04a6edae87dbc4ec07c8dbc2cfc0ada27))
* **showcase:** show quizzes as solved, non-interactive examples ([88a9c39](https://github.com/cemalcici/dokuders/commit/88a9c39d8277bdcd3f417bb94fbd6822b96c1ed9))
* **sources:** register eight new documentation sources ([72d0515](https://github.com/cemalcici/dokuders/commit/72d05150d0c27add0f320a516bd3d3d78e96b424))
* **sources:** register the dokuders documentation site as a source ([78efddc](https://github.com/cemalcici/dokuders/commit/78efddc555d3af9511a4a0e605c9a4bc02959996))
* **web:** keep course approval in view and ask for the goal first ([5cd54e9](https://github.com/cemalcici/dokuders/commit/5cd54e9eb7d8ff30a505113d5e60056f82d716be))
* **web:** merge the cobalt redesign before the presentation ([832ed87](https://github.com/cemalcici/dokuders/commit/832ed87f48761f5d8170b90fe36059d7a6732e71))
* **web:** move sign-in to /giris and polish course list, home and profile ([7e6a30b](https://github.com/cemalcici/dokuders/commit/7e6a30b17d79b2442b106416617301fcdeee0714))
* **web:** serve IBM Plex Sans, Familjen Grotesk and JetBrains Mono from the app ([6294ecb](https://github.com/cemalcici/dokuders/commit/6294ecb8b4b29fa390ca64eee2d0b105800d23be))
* **web:** split navigation by sign-in state and say "kurulum şifresi" ([b3515e9](https://github.com/cemalcici/dokuders/commit/b3515e9118d7d470d8ec17dc7bfa0a4b0c73fcfe))
* **web:** switch to a cobalt accent and larger type scale ([da027cb](https://github.com/cemalcici/dokuders/commit/da027cb958282d0583bd02ea553b66cf8c41be0b))


### Bug Fixes

* **agents:** always ask a scope question, vary exercises and tighten hints ([af1f19f](https://github.com/cemalcici/dokuders/commit/af1f19fc0322cc5450574ac3dcb1b529039265d3))
* **agents:** keep hints to one step, vary exercises and check every requested part ([0e7c13b](https://github.com/cemalcici/dokuders/commit/0e7c13bffec3f0ec8f369bbdd80d66e043101579))
* **agents:** tell the model why its tool input was rejected ([761a318](https://github.com/cemalcici/dokuders/commit/761a31844d24e3bdefb84ae5c0c0d4ebad7817e0))
* **agents:** verify missing topics against real page headings ([22b710c](https://github.com/cemalcici/dokuders/commit/22b710c694f30af4ec396a33fb93668ca6d63942))
* **deploy:** require DOKUDERS_PUBLIC_URL instead of a hardcoded domain in production compose ([a72f10c](https://github.com/cemalcici/dokuders/commit/a72f10ceb608975f38530787841e69ac978fb4a9))
* **rag:** include sections whose heading matches the query ([3cefd3d](https://github.com/cemalcici/dokuders/commit/3cefd3dd32cb22708bce3a8b9777547741bd47ab))
* **security:** add response headers and harden containers ([3282b98](https://github.com/cemalcici/dokuders/commit/3282b987f486dc534eb71e84787c54dd8260e227))
* show source names in the profile and keep term spelling consistent ([3c886b3](https://github.com/cemalcici/dokuders/commit/3c886b318c2d897594873992cd5e0165fff2e10a))
* **web:** keep the lesson chat send button visible on short screens ([41ab8f4](https://github.com/cemalcici/dokuders/commit/41ab8f48547c5e3670b35d62abf0df6c998d29b9))
* **web:** keep the newest chat message in view ([42f6a92](https://github.com/cemalcici/dokuders/commit/42f6a92e3e38ff96723d790bc904e70077e56550))
* **web:** let the approval bar wrap on narrow phones ([1ec0b31](https://github.com/cemalcici/dokuders/commit/1ec0b312ffe5474890dff37338cdf24c9df5b5b3))
* **web:** render inline code in quiz texts and name card links ([7c3c89f](https://github.com/cemalcici/dokuders/commit/7c3c89f97196cd4c62c64844c0d42c75d41cfe8a))
* **web:** restore page widths, landmarks, readable quiz options and install links ([970e354](https://github.com/cemalcici/dokuders/commit/970e3545e1ff81d0777b2b60f41d4bee00701239))


### Documentation

* add bilingual README, ARCHITECTURE, CONTRIBUTING and MkDocs site with per-language llms.txt ([439a232](https://github.com/cemalcici/dokuders/commit/439a232d7ab65e9f0d7196b3b8d1ebd624009a5c))
* add security policy and secure installation guide ([66b1cf2](https://github.com/cemalcici/dokuders/commit/66b1cf26558cd40a1fa24a12310acabe07ab2942))
* add third-party notices ([46a5cc4](https://github.com/cemalcici/dokuders/commit/46a5cc45a473ec64d00e86247fa1b15185de0ff2))
* match the documentation to the current code before the first release ([9520e35](https://github.com/cemalcici/dokuders/commit/9520e35040c9a5ba90649b380d3cd209a3ad5722))
