const { chromium } = require("playwright");
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch();
  try {
    for (const w of [1440, 390]) {
      const page = await browser.newPage({
        viewport: { width: w, height: w > 500 ? 940 : 844 },
      });
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => {
        if (m.type() === "error") errors.push(m.text());
      });
      await page.goto(
        process.argv.includes("--online")
          ? "https://mkcabrera566-lgtm.github.io/SupplierPilot-AI/"
          : require("node:url").pathToFileURL("demo/index.html").href,
      );
      page.setDefaultTimeout(3000);
      await page.waitForSelector("#submit");
      assert(
        await page.evaluate(() => document.body.scrollWidth <= innerWidth),
      );
      if (process.argv.includes("--screenshots"))
        await page.screenshot({
          path: "docs/images/" + (w > 500 ? "review" : "mobile") + ".png",
          fullPage: true,
        });
      for (let i = 0; i < 4; i++) {
        await page.click('[data-id="' + i + '"]');
        await page.click("#suggest");
        assert(await page.isDisabled("#submit"));
        await page.click("[data-file=xlsx]");
        await page.click("[data-file=docx]");
        if (i === 3 && w > 500)
          if (process.argv.includes("--screenshots"))
            await page.screenshot({
              path: "docs/images/manual.png",
              fullPage: true,
            });
        await page.click("#submit");
        assert.equal(
          await page.innerText("#status"),
          i === 2 ? "已通过" : "已退回",
        );
        const [d] = await Promise.all([
          page.waitForEvent("download"),
          page.click("#download"),
        ]);
        assert.equal(
          JSON.parse(require("fs").readFileSync(await d.path())).simulation,
          true,
        );
      }
      await page.click("#reset");
      assert.equal(await page.innerText("#count"), "4 待办");
      assert.deepEqual(errors, []);
      console.log(w, "ok");
      await page.close();
    }
  } finally {
    await browser.close();
  }
})();
