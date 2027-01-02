/* Record what the site does in one minute: one search, in seven scenes.

   Each frame is a picture of a stage that shows the page, and a caption in a
   band below it. So the film runs smoothly on a slow machine, too. It leaves
   out the waiting, and the caption then says how long the wait really was. */
/* global document, window */
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, readdir, stat, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { argv } from "node:process";

import { chromium, expect } from "@playwright/test";

const texts = {
  en: {
    file: "demo",
    poster: "One minute: how to find research data",
    question: "Is there any data about coral reefs from 2025?",
    period: "Period",
    noDates: "No dates given",
    later: (seconds) => `${seconds} seconds later`,
    scenes: {
      ask: "Ask for the data you need in one sentence.",
      summary: "A short AI summary links to the datasets. It can be wrong.",
      unconfirmed: "A dataset without dates is listed too, as unconfirmed.",
      compare: "Compare two datasets side by side.",
      description: "See what the description of a dataset leaves out.",
      citation: "Download the citation for Zotero and similar programs.",
      dataset: "Open the dataset and its files on depositar.",
    },
    wordsPerSecond: 3,
    words: (text) => text.split(/\s+/).length,
  },
  "zh-TW": {
    file: "demo.zh-TW",
    poster: "一分鐘看懂怎麼找研究資料",
    question: "有沒有 2025 年的珊瑚礁資料？",
    period: "時間",
    noDates: "資料沒有標示時間",
    later: (seconds) => `${seconds} 秒後`,
    scenes: {
      ask: "想找什麼資料，用一句話問就可以。",
      summary: "先看 AI 摘要，再點編號核對。AI 可能會出錯。",
      unconfirmed: "沒有寫日期的資料集也會列出，並註明待確認。",
      compare: "並排比較兩筆資料集。",
      description: "看看資料集的說明還缺了什麼。",
      citation: "下載引用資料，可匯入 Zotero 等軟體。",
      dataset: "到 depositar 開啟資料集和檔案。",
    },
    wordsPerSecond: 5,
    // A foreign name reads as fast as two characters.
    words: (text) => text.replace(/[a-z]+/gi, "••").length,
  },
};
const [baseUrl, outputDir, lang = "en", ...extra] = argv.slice(2);
if (!baseUrl || !outputDir || !texts[lang] || extra.length) {
  throw new Error(
    "Usage: node web/acceptance/demo-video.mjs BASE_URL OUTPUT_DIR [en|zh-TW]",
  );
}
const text = texts[lang];

const size = { width: 1280, height: 720 };
const bandHeight = 96;
const framesPerSecond = 30;
const maxSeconds = 60;
const maxBytes = { video: 5_000_000, poster: 300_000 };
const replyTimeout = 180_000;

const stageHtml = `<!doctype html>
<style>
  * { box-sizing: border-box; margin: 0; }
  body { overflow: hidden; background: #0f3325; }
  #page { position: relative; height: ${size.height}px; overflow: hidden; }
  #camera { position: relative; width: ${size.width}px; transform-origin: 0 0; }
  #picture { display: block; width: 100%; }
  #ring { position: absolute; border: 3px solid #d9480f; border-radius: 12px; }
  #pointer { position: absolute; width: 26px; overflow: visible; }
  #press { fill: #d9480f; }
  #arrow { fill: #1e2521; stroke: #fff; stroke-width: 1.5; }
  #play { position: absolute; inset: 0; margin: auto; width: 150px; }
  #caption {
    display: grid; height: ${bandHeight}px; place-content: center;
    color: #fff; font: 600 36px/1 Inter, "Noto Sans TC", system-ui, sans-serif;
  }
  #before { position: absolute; inset: 0; }
  [hidden] { display: none; }
</style>
<div id="page">
  <div id="camera">
    <img id="picture" alt="">
    <div id="ring"></div>
    <svg id="pointer" viewBox="0 0 20 28">
      <circle id="press" cx="2" cy="2" r="18" />
      <path id="arrow" d="M1 1v21l5-5 4 9 4-2-4-8h7z" />
    </svg>
  </div>
  <svg id="play" viewBox="0 0 100 100" hidden>
    <circle cx="50" cy="50" r="48" fill="#0f3325" />
    <path d="M40 30v40l32-20z" fill="#fff" />
  </svg>
</div>
<p id="caption"></p>
<img id="before" alt="">`;

/** Put everything in its place. This runs in the browser. */
async function draw(view) {
  const { camera, pointer, ring, press, fade, caption, pictures } = view;
  const part = (id) => document.getElementById(id);
  for (const [id, source] of Object.entries(pictures)) {
    part(id).src = source;
    await part(id).decode();
  }
  part("camera").style.transform =
    `scale(${camera.zoom}) translate(${-camera.x}px, ${-camera.y}px)`;
  const at = { left: pointer.x, top: pointer.y };
  for (const [id, box] of [
    ["pointer", at],
    ["ring", ring.box],
  ])
    for (const [side, length] of Object.entries(box))
      part(id).style[side] = `${length}px`;
  part("ring").style.opacity = ring.opacity;
  part("press").style.opacity = press / 2;
  part("before").style.opacity = fade;
  part("caption").textContent = caption;
}

const wholePage = { x: 0, y: 0, zoom: 1 };
const dataUrl = (jpeg) => `data:image/jpeg;base64,${jpeg.toString("base64")}`;
// It starts and ends gently.
const eased = (part) => part * part * (3 - 2 * part);

function between(from, to, part) {
  if (typeof to === "number") return from + (to - from) * part;
  return Object.fromEntries(
    Object.keys(to).map((key) => [key, between(from[key], to[key], part)]),
  );
}

/** Look at this part of the page from near. All texts are in its middle. */
function closeUp({ y, height }, zoom = 1.5) {
  const hidden = size.height - size.height / zoom;
  const centred = y + height / 2 - size.height / zoom / 2;
  return {
    zoom,
    x: (size.width - size.width / zoom) / 2,
    y: Math.min(Math.max(centred, 0), hidden),
  };
}

/** Playwright brings this program along. It writes WebM, and nothing else. */
async function startEncoder(file) {
  const [browsers] = chromium.executablePath().split(/[\\/]chromium/);
  const folders = await readdir(browsers);
  const folder = join(
    browsers,
    folders.find((name) => /^ffmpeg-/.test(name)),
  );
  const program = (await readdir(folder)).find((name) => /^ffmpeg/.test(name));
  const input = `-f image2pipe -framerate ${framesPerSecond} -c:v mjpeg -i pipe:`;
  const output =
    "-c:v libvpx -pix_fmt yuv420p -deadline good -cpu-used 0" +
    " -b:v 500k -crf 24 -qmax 42 -static-thresh 100 -g 300";
  return spawn(
    join(folder, program),
    ["-loglevel", "error", ...`${input} ${output}`.split(" "), "-y", file],
    { stdio: ["pipe", "inherit", "inherit"] },
  );
}

class Film {
  #frames = 0;
  #last;
  #captionStart = 0;
  #view = {
    camera: wholePage,
    pointer: { x: 1100, y: 640 },
    ring: { box: { left: 0, top: 0, width: 0, height: 0 }, opacity: 0 },
    press: 0,
    fade: 0,
    caption: "",
    pictures: {},
  };

  /** The page that the film shows. */
  page;
  captions = [];

  constructor(stage, encoder) {
    this.stage = stage;
    this.input = encoder.stdin;
    this.encoded = once(encoder, "close").then(([code]) => {
      if (code !== 0) throw new Error("ffmpeg couldn't write the video.");
    });
    // The next frame or the end of the film reports it.
    this.encoded.catch(() => undefined);
    this.input.on("error", () => undefined);
  }

  get seconds() {
    return this.#frames / framesPerSecond;
  }

  async #write() {
    this.#frames += 1;
    if (!this.input.write(this.#last))
      await Promise.race([once(this.input, "drain"), this.encoded]);
  }

  async #draw() {
    await this.stage.evaluate(draw, this.#view);
    this.#view.pictures = {};
  }

  /** Show for this time what is there already. */
  async hold(seconds) {
    for (let left = seconds * framesPerSecond; left >= 1; left -= 1)
      await this.#write();
  }

  /** Hold until everybody has had the time to read the caption. */
  async holdCaption(seconds) {
    const { words, wordsPerSecond } = text;
    const needed = 1 + words(this.#view.caption) / wordsPerSecond;
    const shown = this.seconds - this.#captionStart;
    await this.hold(Math.max(seconds, needed - shown));
  }

  /** Move parts of the view, and scroll the page if there is a way to go. */
  async move(seconds, target, scroll) {
    const from = this.#view;
    const count = Math.round(seconds * framesPerSecond);
    for (let frame = 1; frame <= count; frame += 1) {
      const part = eased(frame / count);
      const moved = Object.fromEntries(
        Object.keys(target).map((key) => [
          key,
          between(from[key], target[key], part),
        ]),
      );
      this.#view = { ...this.#view, ...moved };
      if (scroll) {
        await this.#scrollTo(between(scroll.from, scroll.to, part));
        await this.shoot();
      }
      await this.#draw();
      this.#last = await this.stage.screenshot({ type: "jpeg", quality: 95 });
      await this.#write();
    }
  }

  #scrollTo(top) {
    return this.page.evaluate((y) => {
      window.scrollTo({ top: y, behavior: "instant" });
    }, top);
  }

  async #wayTo(part, top) {
    const from = await this.page.evaluate(() => window.scrollY);
    return { from, to: from + (await part.boundingBox()).y - top };
  }

  /** Scroll until this part stands so far below the upper edge. */
  async scroll(part, top, view) {
    await this.move(1, view, await this.#wayTo(part, top));
  }

  /** Scroll without showing it, for the next scene. */
  async jump(part, top) {
    await this.#scrollTo((await this.#wayTo(part, top)).to);
  }

  /** Take a new picture of the page. */
  async shoot() {
    const jpeg = await this.page.screenshot({
      type: "jpeg",
      quality: 95,
      animations: "disabled",
    });
    this.#view.pictures.picture = dataUrl(jpeg);
  }

  /** Show what has changed on the page after a click. */
  async update() {
    await this.shoot();
    await this.move(1 / framesPerSecond, {});
  }

  /** Let the next view appear slowly over the last one. */
  async dissolve({ caption, camera = wholePage }) {
    if (this.#last) this.#view.pictures.before = dataUrl(this.#last);
    if (caption !== this.#view.caption) {
      this.#captionStart = this.seconds;
      this.captions.push([this.seconds, caption]);
    }
    this.#view = {
      ...this.#view,
      camera,
      caption,
      fade: this.#last ? 1 : 0,
      ring: { ...this.#view.ring, opacity: 0 },
    };
    await this.shoot();
    await this.move(0.4, { fade: 0 });
  }

  /** Draw a ring around this part of the page. */
  async mark(box) {
    const gap = 6;
    const around = {
      left: box.x - gap,
      top: box.y - gap,
      width: box.width + 2 * gap,
      height: box.height + 2 * gap,
    };
    this.#view.ring = { box: around, opacity: 0 };
    // The pointer must not lie on the words.
    const pointer = {
      x: box.x + box.width - 40,
      y: around.top + around.height - 8,
    };
    await this.move(0.7, { pointer, ring: { box: around, opacity: 1 } });
  }

  async unmark() {
    await this.move(0.3, { ring: { ...this.#view.ring, opacity: 0 } });
  }

  /** Lead the pointer there, and click. */
  async click(part, across = 0.5) {
    const box = await part.boundingBox();
    const pointer = {
      x: box.x + box.width * across,
      y: box.y + box.height * 0.6,
    };
    await this.move(0.8, { pointer });
    await this.move(0.15, { press: 1 });
    await part.click();
    await this.move(0.15, { press: 0 });
  }

  /** Write a question as a person does, but a little faster. */
  async type(box, question) {
    const pause = 2.4 / question.length;
    for (const letter of question) {
      await box.pressSequentially(letter);
      await this.update();
      await this.hold(pause - 1 / framesPerSecond);
    }
  }

  /** Save the picture that stands there before somebody starts the video. */
  async savePoster(file) {
    const { caption } = this.#view;
    const hide = (hidden) => {
      document.getElementById("play").toggleAttribute("hidden", hidden);
      document.getElementById("pointer").toggleAttribute("hidden", !hidden);
    };
    this.#view.caption = text.poster;
    await this.#draw();
    await this.stage.evaluate(hide, false);
    await writeFile(file, await this.stage.screenshot());
    await this.stage.evaluate(hide, true);
    this.#view.caption = caption;
    await this.#draw();
  }

  async end() {
    this.input.end();
    await this.encoded;
  }
}

/** Count the seconds from the question to the first citation. */
async function replyTime(site) {
  const timeout = replyTimeout;
  await site.waitForRequest(
    (request) =>
      request.method() === "POST" &&
      new URL(request.url()).pathname === "/api/turn",
    { timeout },
  );
  const sent = Date.now();
  await site.locator(".overview-cite").first().waitFor({ timeout });
  return Math.round((Date.now() - sent) / 1_000);
}

/** Ask, and leave out the wait for the answer. */
async function askScene(film, site) {
  const form = site.getByRole("search");
  const box = form.getByRole("textbox");
  await film.dissolve({ caption: text.scenes.ask });
  await film.hold(1.5);
  await film.move(1, { camera: closeUp(await form.boundingBox()) });
  await film.click(box, 0.8);
  await film.type(box, text.question);
  await film.hold(0.4);
  // The film takes longer to draw than to watch, so this counts on its own.
  const waited = replyTime(site);
  // It can fail while the film still draws. The end of this scene reports it.
  waited.catch(() => undefined);
  await film.click(form.getByRole("button"));
  const progress = await site.locator(".search-progress").boundingBox();
  await film.dissolve({
    caption: text.scenes.ask,
    camera: closeUp(progress),
  });
  await film.hold(0.8);
  return waited;
}

async function summaryScene(film, site, waited, poster) {
  await film.dissolve({ caption: text.later(waited) });
  await film.savePoster(poster);
  await film.hold(1.5);
  const summary = site.locator(".overview").first();
  const camera = closeUp(await summary.boundingBox());
  await film.dissolve({ caption: text.scenes.summary, camera });
  await film.holdCaption(6);
  const cite = summary.locator(".overview-cite").first();
  const cited = (await cite.getAttribute("href")).slice(1);
  await film.click(cite);
  await film.dissolve({
    caption: text.scenes.summary,
    camera: closeUp(await site.locator(`[id="${cited}"]`).boundingBox()),
  });
  await film.hold(1.5);
}

/** A click on a citation can have opened a part already. */
const isClosed = async (button) =>
  (await button.getAttribute("aria-expanded")) === "false";

/** The caption is about a dataset without dates, not without an end date. */
const undated = (site) =>
  site
    .locator(".result-card", {
      has: site.locator(".card-note.unknown", { hasText: text.noDates }),
    })
    .first();

async function unconfirmedScene(film, site) {
  const more = site.locator(".more-results-toggle");
  await film.jump(more, 260);
  await film.dissolve({
    caption: text.scenes.unconfirmed,
    camera: closeUp(await more.boundingBox()),
  });
  const card = undated(site);
  if (await isClosed(more)) {
    await film.click(more);
    await film.update();
  }
  const { height } = await card.boundingBox();
  // The heading of these results stands above the first of them.
  const camera = closeUp({ y: 80, height });
  await film.scroll(card, 120, { camera });
  const note = card.locator(".card-note.unknown");
  await film.mark(await note.boundingBox());
  await film.holdCaption(4);
  await film.unmark();
}

const detailsToggle = (card) => card.locator(":scope > .card-toggle");
const middle = closeUp({ y: 420, height: 0 });

async function compareScene(film, site) {
  const cards = site.locator(".result-card:visible");
  const [first, second] = [cards.first(), cards.nth(1)];
  const choice = (card) => card.locator(".card-actions button").first();
  if (await isClosed(detailsToggle(first))) {
    await film.jump(first, 120);
    await film.dissolve({
      caption: text.scenes.compare,
      camera: closeUp(await first.boundingBox()),
    });
    await film.click(detailsToggle(first));
  }
  // The whole description can fill the page. Leave it out.
  await film.jump(choice(first), 420);
  await film.dissolve({ caption: text.scenes.compare, camera: middle });
  await film.click(choice(first));
  await film.update();
  await film.hold(0.3);
  // The same again for the next dataset, so its details are open already.
  if (await isClosed(detailsToggle(second)))
    await detailsToggle(second).click();
  await film.jump(choice(second), 420);
  await film.dissolve({ caption: text.scenes.compare, camera: middle });
  await film.click(choice(second));
  await film.update();
  await film.click(second.locator('.card-actions [aria-haspopup="dialog"]'));
  const table = site.locator("dialog.comparison");
  const period = table.locator("tr", {
    has: site.getByRole("rowheader", { name: text.period, exact: true }),
  });
  await period.scrollIntoViewIfNeeded();
  await film.dissolve({
    caption: text.scenes.compare,
    // The table fills the page. Its heading and the periods are at its top.
    camera: closeUp({ y: 0, height: 0 }, 1.2),
  });
  await film.hold(1);
  await film.mark(await period.boundingBox());
  await film.holdCaption(3);
  await table.locator(".comparison-heading button").first().click();
}

async function descriptionScene(film, site) {
  const card = undated(site);
  const link = card.locator('a[href^="/dataset/"]');
  await film.jump(card, 120);
  await film.dissolve({
    caption: text.scenes.description,
    camera: closeUp(await card.boundingBox()),
  });
  if (await isClosed(detailsToggle(card))) {
    await film.click(detailsToggle(card));
    await film.update();
  }
  await film.scroll(link, 420, { camera: middle });
  const [opened] = await Promise.all([
    site.context().waitForEvent("page"),
    film.click(link),
  ]);
  const score = opened.locator(".score");
  await expect(score).toBeVisible({ timeout: 30_000 });
  film.page = opened;
  const missing = opened.locator("li.missing").first();
  const { y } = await opened.locator("h1").boundingBox();
  const row = await missing.boundingBox();
  await film.dissolve({
    caption: text.scenes.description,
    camera: closeUp({ y, height: row.y + row.height - y }, 1.3),
  });
  await film.hold(1.5);
  await film.mark(row);
  await film.holdCaption(3);
  film.page = site;
  await opened.close();
}

async function citationScene(film, site) {
  // The details of this card are still open. The button for the citation
  // stands before the link to the description check.
  const card = site.locator(".result-card:visible").first();
  const button = card.locator('button:has(+ a[href^="/dataset/"])');
  await film.jump(button, 420);
  await film.dissolve({ caption: text.scenes.citation, camera: middle });
  await film.hold(1);
  await Promise.all([site.waitForEvent("download"), film.click(button)]);
  await film.mark(await button.boundingBox());
  await film.holdCaption(3);
}

/** End where the data is. The film shows the way there, and stays here. */
async function datasetScene(film, site) {
  const card = site.locator(".result-card:visible").first();
  await detailsToggle(card).click();
  await film.jump(card, 200);
  await film.dissolve({
    caption: text.scenes.dataset,
    camera: closeUp(await card.boundingBox()),
  });
  await film.mark(await card.locator(".card-title a").boundingBox());
  await film.holdCaption(2.5);
}

async function openSite(browser) {
  const site = await browser.newPage({
    viewport: size,
    // A close-up of the page stays sharp.
    deviceScaleFactor: 2,
    colorScheme: "light",
    locale: lang,
    reducedMotion: "reduce",
  });
  const url = new URL(baseUrl);
  url.searchParams.set("lang", lang);
  await site.goto(url.href);
  await expect(site.locator("html")).toHaveAttribute("lang", lang);
  const box = site.getByRole("search").getByRole("textbox");
  await expect(box).toBeEditable({ timeout: replyTimeout });
  await expect(site.locator(".access-status")).toHaveCount(0);
  return site;
}

async function record(browser, files) {
  const site = await openSite(browser);
  const stage = await browser.newPage({
    viewport: { ...size, height: size.height + bandHeight },
  });
  await stage.setContent(stageHtml);
  const film = new Film(stage, await startEncoder(files.video));
  film.page = site;
  try {
    const waited = await askScene(film, site);
    await summaryScene(film, site, waited, files.poster);
    await unconfirmedScene(film, site);
    await compareScene(film, site);
    await descriptionScene(film, site);
    await citationScene(film, site);
    await datasetScene(film, site);
  } catch (error) {
    // Show what the page looked like instead.
    await site.screenshot({ path: join(outputDir, "failed.png") });
    throw error;
  } finally {
    await film.end();
  }
  return film;
}

await mkdir(outputDir, { recursive: true });
const files = {
  video: join(outputDir, `${text.file}.webm`),
  poster: join(outputDir, `${text.file}.png`),
};
const browser = await chromium.launch({ channel: "chromium" });
try {
  const { captions, seconds } = await record(browser, files);
  for (const [start, caption] of [...captions, [seconds, "end"]])
    console.log(`${start.toFixed(1).padStart(5)} s  ${caption}`);
  if (seconds > maxSeconds) throw new Error("The video is too long.");
  for (const [name, limit] of Object.entries(maxBytes)) {
    const { size: bytes } = await stat(files[name]);
    console.log(`${files[name]}: ${bytes} bytes`);
    if (bytes > limit) throw new Error(`The ${name} is too large.`);
  }
} finally {
  await browser.close();
}
