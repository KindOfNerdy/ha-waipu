// What each card offers in each state, and that nothing keeps spinning there.
const { test, expect, CARDS, DAY, GUIDE, LIVE, REMINDERS, RECORDINGS, RUNNING, TV, UPCOMING, at, hass, recording, recordings, reminders, states } =
  require("./tv");

const offers = (card) =>
  card.get("[data-act]:not([disabled])").evaluateAll((all) => [...new Set(all.map((el) => el.dataset.act))].sort());
const expectOffers = async (card, expected) => expect(await offers(card)).toEqual([...expected].sort());
const ids = (card, selector) => card.get(selector).evaluateAll((all) => all.map((el) => el.dataset.id));
// The dot beside "live" and "recording" may go on
const expectCalm = (card) => card.expectRest("onair");

const ZAP = ["next", "power", "previous"];
const SEEK = ["back", "forward"];
const PLAYER = {
  full: {
    live: ["back", "channel", "pause", "record", "restart", ...ZAP],
    behind: [...SEEK, "channel", "pause", "record", "restart", ...ZAP],
    paused: [...SEEK, "channel", "play", "record", "restart", ...ZAP],
    recording: [...SEEK, "channel", "pause", ...ZAP],
    library: [...SEEK, "channel", "pause", ...ZAP],
    unknown: ["channel", "pause", ...ZAP],
    idle: ["channel", ...ZAP],
    off: ["channel", "power"],
    unavailable: [],
  },
  compact: { live: ["channel", "power"], paused: ["channel", "power"], off: ["channel", "power"], unavailable: [] },
  row: { live: ["pause"], paused: ["play"], recording: ["pause"], idle: ["power"], off: ["power"], unavailable: [] },
};
for (const [mode, all] of Object.entries(PLAYER)) {
  for (const [state, expected] of Object.entries(all)) {
    test(`waipu-card ${mode}: ${state}`, async ({ card }) => {
      await card.mount("waipu-card", { mode }, hass());
      await card.set(states({ player: TV[state] }));
      await expectOffers(card, expected);
      await expect(card.get(".bar")).toHaveCount(["unknown", "idle", "off", "unavailable"].includes(state) ? 0 : 1);
      await expect(card.get(".dot")).toHaveCount(["live", "behind", "paused"].includes(state) ? 1 : 0);
      await expectCalm(card);
      await card.expectFits();
    });
  }
}

// [card, what, config, changes, what it offers, only a hint instead of content]
const STATES = [
  ["waipu-card", "a recording is running", {}, { recordings: RUNNING }, ["back", "channel", "pause", "restart", "stop_record", ...ZAP]],
  ["waipu-card", "no recordings in the plan", {}, { recordings: null }, ["back", "channel", "pause", "restart", ...ZAP]],
  ["waipu-card", "no channels", { mode: "compact" }, { player: { attributes: { channels: [] } } }, ["power"]],
  ["waipu-channels-card", "live", {}, {}, ["toggle", "tune"]],
  ["waipu-channels-card", "a recording is running", {}, { recordings: RUNNING }, ["stop_record", "toggle", "tune"]],
  ["waipu-channels-card", "off", {}, { player: TV.off }, ["toggle", "tune"]],
  ["waipu-channels-card", "unavailable", {}, { player: TV.unavailable }, [], true],
  ["waipu-channels-card", "no program yet", {}, { one_now: null, two_now: null, three_now: null }, [], true],
  ["waipu-recordings-card", "new ones", {}, {}, ["delete", "play", "tab"]],
  ["waipu-recordings-card", "one is running", {}, { recordings: RUNNING }, ["delete", "play", "stop", "tab"]],
  ["waipu-recordings-card", "available ones", { tab: "available" }, {}, ["delete", "group", "play", "tab"]],
  ["waipu-recordings-card", "planned ones", { tab: "planned" }, {}, ["delete", "tab"]],
  ["waipu-recordings-card", "none", {}, { recordings: recordings([]) }, ["tab"], true],
  ["waipu-recordings-card", "unavailable", {}, { recordings: { state: "unavailable", attributes: { recordings: undefined } } }, ["tab"], true],
  ["waipu-recordings-card", "not in the plan", {}, { recordings: null }, [], true],
  ["waipu-guide-card", "live", {}, {}, ["select"]],
  ["waipu-guide-card", "unavailable", {}, { player: TV.unavailable }, ["select"]],
  ["waipu-reminders-card", "some", {}, {}, ["enabled", "new", "toggle_open"]],
  ["waipu-reminders-card", "none", {}, { reminders: reminders([]) }, ["new"], true],
  ["waipu-reminders-card", "unavailable", {}, { reminders: { state: "unavailable", attributes: { reminders: undefined, upcoming: undefined } } }, ["new"], true],
  ["waipu-channel-row", "live", {}, {}, ["channel"]],
  ["waipu-channel-row", "off", {}, { player: TV.off }, ["channel"]],
  ["waipu-channel-row", "unavailable", {}, { player: TV.unavailable }, []],
];
for (const [type, name, config, changes, expected, hint = false] of STATES) {
  test(`${type}: ${name}`, async ({ card }) => {
    await card.mount(type, config, hass(changes));
    await expectOffers(card, expected);
    await expect(card.get(".empty")).toHaveCount(hint ? 1 : 0);
    await expectCalm(card);
    await card.expectFits();
  });
}

for (const type of CARDS) {
  test(`${type}: without the integration it says so`, async ({ card }) => {
    await card.mount(type, {}, { states: {}, guide: null });
    await expect(card.get(type === "waipu-channel-row" ? ".none" : ".empty")).not.toBeEmpty();
    await expectOffers(card, []);
  });

  test(`${type}: names are text, not HTML`, async ({ card }) => {
    const name = `<b class="bad">Mine</b> & "more"`;
    const channels = [{ id: `"><b class="bad">`, name }, ...LIVE.player.attributes.channels];
    await card.mount(type, { name }, hass({
      player: { attributes: { channels, media_title: name, episode_title: name } },
      one_now: { state: name },
      recordings: recordings([recording("film", name, "FINISHED", -DAY, { is_new: true })]),
      reminders: reminders([{ ...REMINDERS[1], station: name, title: name }]),
    }, { guide: { ...GUIDE, stations: [{ ...GUIDE.stations[1], name }, { ...GUIDE.stations[0], programs: [{ ...GUIDE.stations[0].programs[1], title: name }] }] } }));
    await expect(card.get(".bad")).toHaveCount(0);
    await expect(card.get("ha-card, .name").first()).toContainText(name);
  });
}

test("waipu-card: options leave out areas", async ({ card }) => {
  await card.mount("waipu-card", { hide: ["picture", "progress", "controls", "channels"] }, hass());
  await expect(card.get("img, .bar, .controls, select")).toHaveCount(0);
  await expectOffers(card, ["power"]);
});

test("waipu-card: the line for a TV that is off can be left out", async ({ card }) => {
  await card.mount("waipu-card", { mode: "compact", hide: ["off_hint"] }, hass());
  await expectOffers(card, ["back", "channel", "pause", "power", "record", "restart", "next", "previous"]);
  await card.set(states({ player: TV.off }));
  await expectOffers(card, ["channel"]);
});

test("waipu-card: the progress moves with the clock", async ({ card, page }) => {
  await card.mount("waipu-card", {}, hass({ player: TV.recording }));
  const from = card.get(".from");
  await expect(from).toHaveText("11:00");
  await page.clock.runFor(65000);
  await expect(from).toHaveText("12:05");
  const part = () => card.get(".bar").evaluate((el) => parseFloat(el.firstElementChild.style.width));
  expect(await part()).toBeCloseTo((725 / 3600) * 100, 1);
  await card.set(states({ player: TV.live }));
  await card.set(states({ player: { attributes: { ...LIVE.player.attributes, media_duration: undefined, recording_id: undefined } } }));
  await page.clock.runFor(1000);
  expect(await part()).toBeCloseTo(((10 * 60 + 66) / 1800) * 100, 1);
});

test("waipu-channels-card: only the chosen channels, the tuned one marked", async ({ card }) => {
  await card.mount("waipu-channels-card", { channels: ["three", "one"] }, hass());
  expect(await ids(card, ".main-tap")).toEqual(["one", "three"]);
  expect(await ids(card, ".tuned .main-tap")).toEqual(["one"]);
  await card.set(states({ player: TV.off }));
  await expect(card.get(".tuned")).toHaveCount(0);
});

test("waipu-channels-card: each channel offers what it can do", async ({ card }) => {
  await card.mount("waipu-channels-card", {}, hass({ three_now: { attributes: { description: "A rather long text. ".repeat(20) } } }));
  for (const [channel, expected] of [
    ["one", ["details", "record", "record_next", "record_series", "remind_next"]],
    ["two", ["details", "record", "record_next", "remind_next"]],
    ["three", ["details"]],
  ]) {
    await card.get(`[data-act='toggle'][data-id='${channel}']`).click();
    await expect(card.get(".extra")).toHaveCount(1);
    expect((await card.get(".extra button").evaluateAll((all) => all.map((el) => el.dataset.act))).sort(), channel).toEqual(expected);
    await card.expectFits();
  }
  await card.get("[data-act='toggle'][data-id='three']").click();
  await expect(card.get(".extra")).toHaveCount(0);
});

test("waipu-channels-card: a two-parter names its next episode", async ({ card }) => {
  await card.mount("waipu-channels-card", { channels: ["two"] }, hass());
  await expect(card.get(".next")).toContainText("Second part");
});

test("waipu-recordings-card: a series is one entry that opens, a single episode is not", async ({ card }) => {
  await card.mount("waipu-recordings-card", { tab: "available" }, hass());
  expect(await ids(card, ".main-tap")).toEqual(["film", "s:garden", "seen"]);
  await card.get(".main-tap[data-act='group']").click();
  expect(await ids(card, ".main-tap")).toEqual(["film", "s:garden", "show3", "show2", "seen"]);
  await expect(card.get(".episodes .title")).toHaveText(["Garden Show", "Trees"]);
  await expect(card.get(".episodes .desc")).toHaveText(["Roses."]);
  await card.expectFits();
  await card.get(".acts [data-act='group']").click();
  await expect(card.get(".episodes")).toHaveCount(0);
  await card.set(states({ recordings: recordings(RECORDINGS.filter((r) => r.recording_id !== "show2")) }));
  expect(await ids(card, ".main-tap")).toEqual(["film", "show3", "seen"]);
});

test("waipu-recordings-card: starts where something is, planned ones soonest first, as many as set", async ({ card }) => {
  const shown = () => card.get(".tab.on").getAttribute("data-tab");
  await card.mount("waipu-recordings-card", {}, hass());
  expect(await shown()).toBe("new");
  await card.get("[data-tab='planned']").click();
  expect(await ids(card, "[data-act='delete']")).toEqual(["soon", "later"]);
  await card.page.evaluate(() => document.querySelector("waipu-recordings-card").setConfig({ max: 1 }));
  expect(await ids(card, "[data-act='delete']")).toEqual(["soon"]);
  await card.mount("waipu-recordings-card", {}, hass({ recordings: recordings(RECORDINGS.filter((r) => !r.is_new)) }));
  expect(await shown()).toBe("available");
});

test.describe("waipu-guide-card", () => {
  const box = (card, selector) => card.get(selector).boundingBox();

  test("opens on now, the line runs through what is on", async ({ card }) => {
    await card.mount("waipu-guide-card", {}, hass());
    const line = await box(card, ".nowline");
    const view = await box(card, ".scroller");
    expect(line.x).toBeGreaterThan(view.x);
    expect(line.x).toBeLessThan(view.x + view.width / 2);
    await expect(card.get(".now")).toHaveCount(3);
    for (const pid of ["a1", "b1", "c1"]) {
      const on = await box(card, `.now[data-pid='${pid}']`);
      expect(on.x).toBeLessThan(line.x);
      expect(on.x + on.width).toBeGreaterThan(line.x);
    }
    await expect(card.get(".past")).toHaveCount(1);
  });

  test("marks the tuned channel, recordings and reminders", async ({ card }) => {
    await card.mount("waipu-guide-card", {}, hass());
    await expect(card.get(".tuned")).toHaveAttribute("data-sid", "one");
    await expect(card.get(".prog:has(.recdot)")).toHaveCount(2);
    await expect(card.get(".prog:has(.recdot.on)")).toHaveAttribute("data-pid", "b1");
    await expect(card.get(".prog:has(.bell)")).toHaveAttribute("data-pid", "a1");
  });

  test("each program offers what it can do", async ({ card }) => {
    await card.mount("waipu-guide-card", {}, hass());
    for (const [pid, expected] of [
      ["a0", ["details"]],
      ["a1", ["watch", "details", "record", "record_series"]],
      ["a2", ["details", "record", "record_series", "remind", "remind_series"]],
      ["a3", ["details", "record", "remind"]],
      ["b1", ["watch", "details"]],
      ["b2", ["details", "cancel", "remind"]],
      ["c1", ["watch", "details"]],
    ]) {
      // also those outside the visible part
      await card.get(`[data-pid='${pid}']`).evaluate((el) => el.click());
      await expect(card.get(".sel")).toHaveAttribute("data-pid", pid);
      expect(await card.get(".chips button").evaluateAll((all) => all.map((el) => el.dataset.act)), pid).toEqual(expected);
    }
    await card.get("[data-act='close']").click();
    await expect(card.get(".detail, .sel")).toHaveCount(0);
  });

  test("the details fit into the visible part", async ({ card }) => {
    await card.mount("waipu-guide-card", {}, hass());
    await card.get("[data-pid='a1']").click();
    await card.expectFits();
    // the details follow the new width one frame later
    await expect(async () => {
      const view = await box(card, ".scroller");
      const details = await box(card, ".detail");
      expect(details.x).toBeGreaterThanOrEqual(view.x);
      expect(details.x + details.width).toBeLessThanOrEqual(view.x + view.width);
    }).toPass({ timeout: 2000 });
  });

  test("only the chosen channels", async ({ card }) => {
    await card.mount("waipu-guide-card", { channels: ["two"] }, hass());
    await expect(card.get(".grow")).toHaveAttribute("data-sid", "two");
  });
});

test.describe("waipu-reminders-card", () => {
  test("the next one first, the one that is off last", async ({ card }) => {
    await card.mount("waipu-reminders-card", {}, hass());
    expect(await ids(card, "[data-act='enabled']")).toEqual(["daily", "series", "off"]);
    await expect(card.get(".tm")).toHaveText(["20:10", "19:10", "06:00"]);
    await expect(card.get("[data-act='enabled'][aria-checked='true']")).toHaveCount(2);
  });

  test("each one offers what it can do", async ({ card }) => {
    const single = { id: "single", kind: "program", station: "Demo One", title: "Night Train", switch: true, enabled: true, next: at(35) };
    await card.mount("waipu-reminders-card", {}, hass({
      reminders: reminders([...REMINDERS, single], [...UPCOMING, { reminder_id: "single", title: "Night Train", start: at(35) }]),
    }));
    for (const [entry, expected] of [
      ["single", ["switch", "delete"]],
      ["daily", ["switch", "skip", "delete"]],
      ["off", ["switch", "delete"]],
    ]) {
      await card.get(`[data-act='toggle_open'][data-id='${entry}']`).click();
      expect(await card.get(".extra button").evaluateAll((all) => all.map((el) => el.dataset.act)), entry).toEqual(expected);
      await card.expectFits();
    }
  });

  test("tomorrow becomes today at midnight", async ({ card, page }) => {
    await card.mount("waipu-reminders-card", {}, hass());
    const days = card.get(".wd");
    const [today, tomorrow] = await days.allTextContents();
    expect(tomorrow).not.toBe(today);
    await page.clock.fastForward("05:00:00");
    await expect(days.nth(1)).toHaveText(today);
  });

  test("the form fits", async ({ card }) => {
    await card.mount("waipu-reminders-card", {}, hass());
    await card.get("[data-act='new']").click();
    await card.expectFits();
  });
});

for (const [language, time_format, first, last] of [
  ["en", "12", /^8:10\sPM$/, /^6:00\sAM$/],
  ["en", "24", "20:10", "06:00"],
  ["en-US", "language", /^8:10\sPM$/, /^6:00\sAM$/],
  ["en-GB", "language", "20:10", "06:00"],
  ["en-GB", "system", /^8:10\sPM$/, /^6:00\sAM$/], // the browser of the tests is American
  ["de", "12", "20:10", "06:00"],
]) {
  test(`hours as set in Home Assistant: ${language}, ${time_format}`, async ({ card }) => {
    await card.mount("waipu-reminders-card", {}, hass({}, { locale: { language, time_format } }));
    await expect(card.get(".tm").first()).toHaveText(first);
    await expect(card.get(".tm").last()).toHaveText(last);
    await card.mount("waipu-recordings-card", { tab: "planned" }, hass({}, { locale: { language, time_format } }));
    await expect(card.get(".meta").first()).toContainText(last === "06:00" ? "19:30" : /\b7:30\sPM/);
  });
}

test("a wrong configuration is refused", async ({ card }) => {
  const refused = await card.page.evaluate(() =>
    [
      ["waipu-card", { mode: "huge" }],
      ["waipu-card", { hide: "picture" }],
      ["waipu-channels-card", { channels: "one" }],
      ["waipu-recordings-card", { tab: "old" }],
      ["waipu-guide-card", { channels: "one" }],
    ].filter(([type, config]) => {
      try {
        document.createElement(type).setConfig(config);
        return false;
      } catch {
        return true;
      }
    }).length
  );
  expect(refused).toBe(5);
});
