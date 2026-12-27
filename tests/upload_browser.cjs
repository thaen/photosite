// Synthetic browser exercise. Every network route is intercepted. No gallery or AWS access.
const { chromium } = require("playwright");
const fs = require("node:fs");
const assert = require("node:assert/strict");
const path = require("node:path");
const root = path.resolve(__dirname, "../uploader/web");
const origin = "https://photos.troubles-roll-by.net";
const bucket = "https://efj-originals-east-1.s3.us-east-1.amazonaws.com/";
(async () => {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    for (const width of [320, 390, 1280]) {
      const page = await browser.newPage({
        viewport: { width, height: width === 320 ? 568 : 840 },
        hasTouch: width < 600,
      });
      page.setDefaultTimeout(4500);
      const errors = [],
        jobs = new Map(),
        sent = [];
      let failures = 0;
      page.on("pageerror", (e) => errors.push(e.message));
      await page.route("**/*", async (route) => {
        const req = route.request(),
          url = new URL(req.url()),
          endpoint = url.pathname;
        if (url.origin === origin && endpoint === "/add-photos/api") {
          const data = req.postDataJSON();
          if (data.op === "albums")
            return route.fulfill({
              json: {
                albums: ["photostream", "Summer"],
                awake: true,
                limit: 52428800,
              },
            });
          if (data.op === "status")
            return route.fulfill({ json: { jobs: [...jobs.values()] } });
          if (data.op === "start") {
            assert.equal(data.album, "Lake_day");
            assert.equal(data.sha.length, 64);
            jobs.set(data.id, {
              id: data.id,
              album: data.album,
              state: "sending",
              created: 1700000000,
            });
            return route.fulfill({
              json: {
                id: data.id,
                form: { url: bucket, fields: { key: "test" } },
                state: "sending",
              },
            });
          }
          if (data.op === "complete") {
            jobs.get(data.id).state = "published";
            return route.fulfill({ json: { state: "published" } });
          }
        }
        if (req.url() === bucket) {
          if (req.method() === "POST") {
            if (!failures++) return route.abort();
            sent.push(req.postDataBuffer().length);
          }
          return route.fulfill({
            status: 204,
            headers: {
              "Access-Control-Allow-Origin": origin,
              "Access-Control-Allow-Methods": "POST",
            },
          });
        }
        if (
          url.origin === origin &&
          [
            "/add-photos/",
            "/add-photos/upload.js",
            "/add-photos/upload.css",
          ].includes(endpoint)
        ) {
          return route.fulfill({
            path: path.join(root, endpoint.split("/").pop() || "index.html"),
          });
        }
        return route.fulfill({
          body: "",
          contentType: endpoint.endsWith(".css")
            ? "text/css"
            : "text/javascript",
        });
      });
      await page.goto(origin + "/add-photos/");
      await page
        .locator("#album option[value=Summer]")
        .waitFor({ state: "attached" });
      if (process.env.SHOTS)
        await page.screenshot({
          path: process.env.SHOTS + "/photos-" + width + ".png",
          fullPage: true,
        });
      assert.equal(
        await page.evaluate(() => document.body.scrollWidth <= innerWidth),
        true,
      );
      await page.click("#new");
      await page.fill("#title", "Lake day");
      const jpeg = Buffer.from("/9j/4AAQSkZJRgABAQAAAQABAAD/2Q==", "base64");
      const one = { name: "IMG_001.jpg", mimeType: "image/jpeg", buffer: jpeg };
      if (width > 600) {
        await page.evaluate(() => {
          const dt = new DataTransfer();
          dt.items.add(
            new File(["example"], "dropped.heic", { type: "image/heic" }),
          );
          document
            .getElementById("drop")
            .dispatchEvent(
              new DragEvent("drop", { dataTransfer: dt, bubbles: true }),
            );
        });
        await page.getByText("dropped.heic").waitFor();
        await page.click("#clear");
      }
      await page.setInputFiles("#files", [
        one,
        one,
        {
          name: "Lake.HEIC",
          mimeType: "image/heic",
          buffer: Buffer.from("fixture"),
        },
      ]);
      await page.click("#send");
      await page.getByRole("button", { name: "Retry" }).click();
      await page.getByText("Published", { exact: true }).nth(1).waitFor();
      assert.equal(sent.length, 2);
      assert.equal(jobs.size, 2);
      assert.equal(
        await page.evaluate(() => document.body.scrollWidth <= innerWidth),
        true,
      );
      await page.reload();
      await page.getByText("Published", { exact: true }).nth(1).waitFor();
      assert.equal(
        await page.getByText("View album").first().getAttribute("href"),
        "/Lake_day/",
      );
      await page.click("#dismiss");
      await page.locator("#recent").waitFor({ state: "hidden" });
      assert.deepEqual(errors, []);
      await page.close();
      console.log("Passed at", width);
    }
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
