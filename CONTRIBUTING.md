# Working on TileMark

What goes with every change, so that the app, its translations and its texts always tell the same story. The [glossary and rules](docs/glossary.md) say what the words mean and what TileMark always does; this page says what to check before a change is finished.

**The rule:** a change is finished when everything below has been checked, not when the code works. Every pull request carries this checklist, and GitHub shows a red cross until every box is ticked. Tick a box when you have *checked* that point, also when nothing had to change.

## The checklist

1. **App.** It works in both layouts, light and dark, on a phone and beside Home Assistant's menu (about 1050 pixels wide). If there was a mockup, the result matches what was agreed.
2. **Rules.** Nothing breaks the [rules](docs/glossary.md#rules). A new rule, name or choice is added to the glossary.
3. **Translations.** Every new or changed text is translated in all languages, and Arabic looks right from right to left. `python3 scripts/i18n_check.py` shows 100% for each.
4. **Guide.** The pages in `docs/` describe how it works now, including keyboard shortcuts and settings.
5. **README.** The feature list, the pictures and the links are still right.
6. **Website.** The front page (`scripts/site/index.html`) mentions what is new and important. `python3 scripts/build_site.py` finds no broken links.
7. **Home Assistant app.** `homeassistant-app/README.md` and `DOCS.md` say the same as the guide. Home Assistant can't show relative links there.
8. **Pictures.** They show the app as it looks now, with **invented** links and groups only. `python3 scripts/screenshots.py` makes them all again.
9. **Changelog and roadmap.** `CHANGELOG.md` says what changed in plain words and is copied to `homeassistant-app/CHANGELOG.md`; the roadmap lists the release under Done.
10. **Tests.** `python3 -m pytest -q` passes, with a test for what is new.

## What GitHub checks by itself

On every pull request: the tests, the checklist, and Home Assistant's own check of the app folder. The tests also catch a text without a translation, a glossary name that differs from the app, a broken link in the guide, a changelog that wasn't copied, a release missing from the roadmap, and a picture that nothing uses.

They can't see whether a text is still *true* or a picture is still current. That is what the ticks are for.

## Releasing

A release makes itself. The version is the newest heading in `CHANGELOG.md`; there is no other place to change it.

1. Merge the pull request into `main`. When its changelog has a new version on top (`## 2.20.0`), GitHub tests and builds `main`, publishes the release `v2.20.0` with that part of the changelog as its text, builds the image, and then sets the version and the picture links of the Home Assistant app. Don't change those by hand.
2. Wait until both runs of **Build image** under [Actions](https://github.com/sevagjb/TileMark/actions/workflows/docker.yml) are green: the one for `main` and the one for the tag.
3. Look at the [website](https://sevagjb.github.io/TileMark/) and at the app in Home Assistant.

**A version can only go up.** When the version on top is lower than the newest release, such as 2.9.2 instead of 2.19.2, the run stops with an error and nothing is released.

**No release:** a change without a new version in the changelog only updates `edge`. To merge something now and release it later, write `## 2.20.0 (unreleased)`, in both changelogs; the release comes when a later pull request takes that mark away.

**When it stops halfway:** open the failed run and choose **Re-run failed jobs**. If the release is there but its image isn't, choose **Run workflow** on the same page, with the tag.

The browser extension has its own version and tag (`ext-v1.2.3`), and is released by hand.

A new feature raises the middle number (2.**15**.0), a fix the last one (2.15.**1**).
