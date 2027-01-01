// A pressed control waits for the answer and always comes to an end.
const { test, expect, hass } = require("./tv");

const program = (pid) => `[data-pid='${pid}']`;
const CONTROLS = [
  ["waipu-card", {}, [], "[data-act='pause']"],
  ["waipu-card", {}, [], "[data-act='record']"],
  ["waipu-card", { mode: "row" }, [], "[data-act='pause']"],
  ["waipu-channels-card", {}, [], "[data-act='tune'][data-id='two']"],
  ["waipu-channels-card", {}, ["[data-act='toggle'][data-id='one']"], "[data-act='record_next']"],
  ["waipu-recordings-card", {}, [], "[data-act='play'][data-id='film']"],
  ["waipu-recordings-card", {}, ["[data-act='delete'][data-id='film']"], "[data-act='delete'][data-id='film']"],
  ["waipu-guide-card", {}, [program("a1")], "[data-act='record']"],
  ["waipu-reminders-card", {}, [], "[data-act='enabled'][data-id='daily']"],
  ["waipu-reminders-card", {}, ["[data-act='new']"], "[data-act='form_save']"],
];
const spins = (page) => page.evaluate(() => window.bench.endless().includes("spin"));

for (const [type, config, before, selector] of CONTROLS) {
  const name = `${type} ${config.mode || ""} ${selector}`;
  const open = async (card, more) => {
    await card.mount(type, config, hass({}, more));
    for (const first of before) await card.get(first).click();
  };

  test(`${name}: spins until it is done`, async ({ card, page }) => {
    await open(card, { waiting: true });
    expect(await spins(page)).toBe(false);
    await card.get(selector).click();
    expect(await spins(page)).toBe(true);
    await page.evaluate(() => window.calling[0].done());
    await card.expectRest("onair");
  });

  test(`${name}: free again without an answer`, async ({ card, page }) => {
    await open(card, { waiting: true });
    await card.get(selector).click();
    await page.clock.runFor(30000);
    await card.expectRest("onair");
    await expect(card.get(selector)).toBeEnabled();
    await expect(card.get(".msg")).toHaveCount(0);
  });

  test(`${name}: free again after an error, with a message for a while`, async ({ card, page }) => {
    await open(card);
    await card.answer({ error: "Not now" });
    await card.get(selector).click();
    await expect(card.get(".msg")).toContainText("Not now");
    await expect(card.get(selector)).toBeEnabled();
    await card.expectRest("onair");
    await card.expectFits();
    await page.clock.runFor(6000);
    await expect(card.get(".msg")).toHaveCount(0);
  });
}

test("a late answer does not end the next call or blame it", async ({ card, page }) => {
  await card.mount("waipu-card", {}, hass({}, { waiting: true }));
  const pause = card.get("[data-act='pause']");
  for (const late of ["done", "fail"]) {
    await pause.click();
    await page.clock.runFor(30000);
    await pause.click();
    await page.evaluate((how) => window.calling.shift()[how](new Error("Not now")), late);
    await expect(card.get(".msg")).toHaveCount(0);
    await expect(pause).toBeDisabled();
    expect(await spins(page)).toBe(true);
    await page.evaluate(() => window.calling.shift().done());
    await expect(pause).toBeEnabled();
    await card.expectRest("onair");
  }
});

test("waipu-channel-row: an error shows and the old channel is back", async ({ card }) => {
  await card.mount("waipu-channel-row", {}, hass());
  await card.answer({ error: "Not now" });
  await card.get("select").selectOption("two");
  await expect(card.get(".msg")).toContainText("Not now");
  await expect(card.get("select")).toHaveValue("one");
  await expect(card.get("select")).toBeEnabled();
});

test("waipu-reminders-card: what was filled in stays after an error, the second try closes the form", async ({ card }) => {
  await card.mount("waipu-reminders-card", {}, hass());
  await card.get("[data-act='new']").click();
  await card.get("[data-field='hour']").selectOption("07");
  await card.answer({ error: "Not now" });
  await card.get("[data-act='form_save']").click();
  await expect(card.get(".msg")).toBeVisible();
  await expect(card.get("[data-field='hour']")).toHaveValue("07");
  await card.answer({});
  await card.get("[data-act='form_save']").click();
  await expect(card.get(".form")).toHaveCount(0);
});

test("waipu-reminders-card: a late answer closes only the form it belongs to", async ({ card, page }) => {
  await card.mount("waipu-reminders-card", {}, hass({}, { waiting: true }));
  const save = card.get("[data-act='form_save']");
  const answer = () => page.evaluate(() => window.calling.shift().done());
  await card.get("[data-act='new']").click();
  await save.click();
  await card.get("[data-act='form_cancel']").click();
  await card.get("[data-act='new']").click();
  await card.get("[data-field='hour']").selectOption("07");
  await save.click();
  await answer();
  await expect(card.get("[data-field='hour']")).toHaveValue("07");
  // still the same form after a change
  await card.get("[data-act='day'][data-day='sun']").click();
  await answer();
  await expect(card.get(".form")).toHaveCount(0);
});

test.describe("waipu-guide-card", () => {
  const answer = (page, guide) => page.evaluate((next) => void (window.guide = next), guide);

  test("waits for the guide, names an error and tries again", async ({ card, page }) => {
    await card.mount("waipu-guide-card", {}, hass({}, { guide: null }));
    await expect(card.get(".empty")).toBeVisible();
    await card.expectRest();
    await answer(page, { error: "Not now" });
    await page.clock.runFor(5 * 60000);
    await expect(card.get(".empty")).toContainText("Not now");
    await answer(page, hass().guide);
    await page.clock.runFor(5 * 60000);
    await expect(card.get(".empty")).toHaveCount(0);
    await expect(card.get(".grow")).toHaveCount(3);
  });

  test("a failed refresh keeps the guide", async ({ card, page }) => {
    await card.mount("waipu-guide-card", {}, hass());
    await answer(page, { error: "Not now" });
    await page.clock.runFor(5 * 60000);
    await expect(card.get(".grow")).toHaveCount(3);
  });

  test("a new recording is marked at once", async ({ card, page }) => {
    await card.mount("waipu-guide-card", {}, hass());
    const guide = hass().guide;
    guide.stations = structuredClone(guide.stations);
    Object.assign(guide.stations[0].programs[3], { recording: "SCHEDULED", recording_id: "new" });
    await answer(page, guide);
    await card.get(program("a3")).click();
    await card.get("[data-act='record']").click();
    await expect(card.get(`${program("a3")} .recdot`)).toHaveCount(1);
    await expect(card.get("[data-act='cancel']")).toBeVisible();
  });
});
