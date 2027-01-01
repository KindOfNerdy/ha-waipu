// The cards stay calm while the states change.
const { test, expect, CARDS, DAY, GUIDE, LIVE, RECORDINGS, REMINDERS, RUNNING, TV, UPCOMING, at, hass, recording, recordings, reminders, states } =
  require("./tv");

const NEXT = { player: { attributes: { ...LIVE.player.attributes, station_id: "two", media_title: "Two-Parter", media_series_title: "Demo Two", start_time: at(-40) } } };
const later = (minutes) => ({ player: { attributes: { media_position: minutes * 60, media_position_updated_at: at(0) } } });
const toggle = (entry) => `[data-act='toggle'][data-id='${entry}']`;

for (const type of CARDS) {
  test(`${type}: other devices do not matter`, async ({ card }) => {
    await card.mount(type, {}, hass());
    await card.expectUntouched({ "light.other": "on" });
  });
}

for (const [type, selector, changes] of [
  ["waipu-card", "[data-act='next']", { player: { attributes: { media_title: "Night Train" } } }],
  ["waipu-channels-card", "[data-act='tune'][data-id='two']", { one_now: { state: "Night Train" } }],
  ["waipu-recordings-card", "[data-act='play'][data-id='film']", { recordings: RUNNING }],
  ["waipu-guide-card", "[data-pid='a1']", { player: TV.off }],
  ["waipu-reminders-card", "[data-act='enabled'][data-id='off']", { reminders: reminders(REMINDERS) }],
]) {
  test(`${type}: a tap counts even if a new value comes in between`, async ({ card, page }) => {
    await card.mount(type, {}, hass());
    await card.get(selector).hover();
    await page.mouse.down();
    await card.set(states(changes));
    await card.get(selector).hover();
    await page.mouse.up();
    if (type === "waipu-guide-card") await expect(card.get(".detail")).toBeVisible();
    else expect(await card.calls()).toHaveLength(1);
  });
}

test.describe("waipu-card", () => {
  for (const mode of ["full", "compact", "row"]) {
    test(`${mode}: new values update the elements instead of building them anew`, async ({ card }) => {
      await card.mount("waipu-card", { mode, hide: [] }, hass());
      await card.expectKept("*", states({ player: { attributes: { media_title: "Cooking Club", entity_picture: "/picture/new.png", episode_title: "Salad" } } }));
      await card.expectKept("*:not([data-act='record'], [data-act='record'] *)", states({ recordings: RUNNING }));
      await card.expectKept("*", states({ player: TV.behind }));
      await card.expectKept("*", states({ player: TV.paused }));
      const stays = [".title", ".name", ".left", ".bar", ".controls", ".main", ".main *", "select", "select *", "[data-act='power'] *"];
      await card.expectKept(`:is(${stays})`, states({ player: TV.recording }));
      await card.expectKept("*", states(later(20)));
    });
  }

  test("the buttons do not move", async ({ card }) => {
    await card.mount("waipu-card", {}, hass());
    await card.expectStill("[data-act='next']", states({ player: { attributes: { media_title: "Night Train" } } }), states({ player: { state: "paused" } }), states(NEXT));
    await card.expectStill("[data-act='power']", states({ recordings: RUNNING }), states({ player: TV.recording }), states({ player: TV.idle }));
  });

  test("a new program starts with its own bar, a running one moves on", async ({ card }) => {
    await card.mount("waipu-card", {}, hass());
    await card.expectKept(".bar div", states({ player: TV.behind }));
    await card.set(states(NEXT));
    const width = await card.get(".bar").evaluate((el) => el.firstElementChild.offsetWidth / el.offsetWidth);
    expect(width).toBeCloseTo(40 / 60 - 5 / 60, 1);
    await card.expectKept(".bar div", states({ player: { attributes: { episode_title: "Second part" } } }));
  });
});

test.describe("waipu-channels-card", () => {
  test("new values update the elements instead of building them anew", async ({ card, page }) => {
    await card.mount("waipu-channels-card", {}, hass());
    await card.get(toggle("one")).click();
    await card.expectKept("*:not(.item:nth-child(2) .go, .item:nth-child(2) .go *)", states(NEXT));
    await card.expectKept("*:not([data-act='record'], [data-act='record'] *)", states({ recordings: RUNNING }));
    await card.expectKept("*:not(.item:first-child .bar *)", states({
      one_now: { state: "Harbour News", attributes: { program_id: "one-next", description: "All the news.", start_time: at(-1), stop_time: at(14) } },
    }));
    await expect(card.get(".extra")).toContainText("All the news.");
    const menu = await card.get(".extra").elementHandle();
    await page.clock.runFor(60000);
    expect(await menu.evaluate((el) => el.isConnected)).toBe(true);
  });

  test("opening the menu of a channel leaves the rows alone", async ({ card }) => {
    await card.mount("waipu-channels-card", {}, hass());
    const rows = await card.get(".main-tap").elementHandles();
    await card.get(toggle("three")).click();
    await card.get(toggle("one")).click();
    for (const row of rows) expect(await row.evaluate((el) => el.isConnected)).toBe(true);
  });

  test("a channel that comes back does not touch the others", async ({ card }) => {
    await card.mount("waipu-channels-card", {}, hass());
    const others = ".item:is(:first-child, :last-child), .item:is(:first-child, :last-child) *";
    await card.expectKept(others, { "sensor.demo_two_now": null });
    await expect(card.get(".item")).toHaveCount(2);
    await card.expectKept(others, states({ two_now: LIVE.two_now }));
    await expect(card.get(".item")).toHaveCount(3);
  });
});

test.describe("waipu-recordings-card", () => {
  test("a new recording does not touch the others, nor does a deleted one", async ({ card }) => {
    await card.mount("waipu-recordings-card", { tab: "available" }, hass());
    await card.get(".main-tap[data-act='group']").click();
    await card.expectKept("*", states({ recordings: RUNNING }));
    await expect(card.get(".episodes .item")).toHaveCount(2);
    const rest = RECORDINGS.filter((r) => r.recording_id !== "film");
    await card.expectKept(".tabs *, .group, .group *, .episodes, .episodes *", states({ recordings: recordings(rest) }));
    const watched = rest.map((r) => (r.recording_id === "show3" ? { ...r, is_new: false, position_percentage: 50 } : r));
    await card.expectKept(".list *:not(.badge)", states({ recordings: recordings(watched) }));
  });
});

test.describe("waipu-reminders-card", () => {
  test("new values update the elements instead of building them anew", async ({ card }) => {
    await card.mount("waipu-reminders-card", {}, hass());
    await card.get("[data-act='toggle_open'][data-id='series']").click();
    const skipped = UPCOMING.map((o) => ({ ...o, skipped: !o.skipped }));
    await card.expectKept("*:not(.meta *)", states({ reminders: reminders(REMINDERS.map((r) => ({ ...r, switch: !r.switch })), skipped) }));
    await card.expectKept("*", states({ reminders: reminders([...REMINDERS, { ...REMINDERS[1], id: "new", next: at(2 * DAY) }], skipped) }));
  });

  test("the form keeps focus and input while the card goes on", async ({ card, page }) => {
    await card.mount("waipu-reminders-card", {}, hass());
    await card.get("[data-act='new']").click();
    const items = card.get("[data-act='enabled']");
    let count = 3;
    const grow = () => states({ reminders: reminders(REMINDERS.concat(Array.from({ length: ++count - 3 }, (_, i) => ({ ...REMINDERS[1], id: `new${i}` })))) });
    await card.get("[data-field='once']").check();
    await card.expectKept(".form, .form *", grow());
    await expect(items).toHaveCount(count);
    const minute = card.get("[data-field='minute']");
    await minute.focus();
    await minute.selectOption("45");
    await card.expectKept(".form, .form *", grow());
    await expect(items).toHaveCount(count);
    await expect(minute).toBeFocused();
    await page.clock.runFor(60000);
    await expect(minute).toBeFocused();
    await expect(minute).toHaveValue("45");
    await expect(card.get("[data-field='once']")).toBeChecked();
  });
});

for (const [type, before, selector] of [
  ["waipu-card", null, "select"],
  ["waipu-channel-row", null, "select"],
  ["waipu-reminders-card", "[data-act='new']", "[data-field='station_id']"],
]) {
  test(`${type}: nothing is redrawn under an open drop-down, but right after the choice`, async ({ card, page }) => {
    const channels = [...LIVE.player.attributes.channels, { id: "four", name: "Demo Four" }];
    await card.mount(type, {}, hass());
    if (before) await card.get(before).click();
    const select = card.get(selector);
    await select.focus();
    // the reminders card only looks at its own sensor
    const change = (list) => states({ player: { attributes: { channels: list } }, reminders: LIVE.reminders });
    await card.expectUntouched(change(channels));
    await select.selectOption("two");
    await page.clock.runFor(100);
    await expect(select.locator("option")).toHaveCount(4);
    await card.set(change(channels.slice(0, 2)));
    await expect(select.locator("option")).toHaveCount(2);
  });

  test(`${type}: what waited for the drop-down follows when it is left without a choice`, async ({ card, page }) => {
    await card.mount(type, {}, hass());
    if (before) await card.get(before).click();
    await card.get(selector).focus();
    await card.set(states({ player: { attributes: { channels: LIVE.player.attributes.channels.slice(0, 2) } }, reminders: LIVE.reminders }));
    await card.get(selector).blur();
    await page.clock.runFor(100);
    await expect(card.get(`${selector} option`)).toHaveCount(2);
  });
}

test.describe("waipu-guide-card", () => {
  const program = (pid) => `[data-pid='${pid}']`;
  // without the scrolling that comes with a click in Playwright
  const tap = (card, sid, pid) => card.get(`[data-sid='${sid}']${program(pid)}`).evaluate((el) => el.click());
  const place = (card) => card.get(".scroller").evaluate((el) => [el.scrollLeft, el.scrollTop]);
  const scroll = (card, left, top) => card.get(".scroller").evaluate((el, to) => el.scrollTo(...to), [left, top]);
  const many = { ...GUIDE, stations: GUIDE.stations.concat(
    Array.from({ length: 30 }, (_, i) => ({ ...GUIDE.stations[1], id: `more${i}`, name: `Demo ${i}` }))
  ) };

  test("new values and a new guide update the elements instead of building them anew", async ({ card, page }) => {
    await card.mount("waipu-guide-card", {}, hass());
    await card.get(program("a1")).click();
    await card.expectKept("*", states(NEXT));
    const guide = structuredClone(GUIDE);
    guide.now = at(1);
    guide.stations[0].programs[3].recording = "SCHEDULED";
    await page.evaluate((next) => void (window.guide = next), guide);
    await card.expectKept("*", states({ recordings: RUNNING }));
    await expect(card.get(".recdot")).toHaveCount(3);
    await card.expectKept("*:not(.bell)", states({ reminders: reminders([]) }));
    await expect(card.get(".bell")).toHaveCount(0);
  });

  test("the place stays through taps, updates and the refresh", async ({ card, page }) => {
    await card.mount("waipu-guide-card", {}, hass({}, { guide: many }));
    await scroll(card, 333, 222);
    await card.set(states(NEXT));
    await page.clock.runFor(5 * 60000);
    expect(await place(card)).toEqual([333, 222]);
    await tap(card, "more5", "b2");
    expect(await place(card)).toEqual([333, 222]);
    await card.get("[data-act='close']").click();
    expect(await place(card)).toEqual([333, 222]);
  });

  test("the tapped channel stays where it is while details above it close", async ({ card }) => {
    await card.mount("waipu-guide-card", {}, hass({}, { guide: many }));
    await scroll(card, 0, 300);
    await tap(card, "more5", "b1");
    const row = card.get(".grow[data-sid='more8']");
    const before = await row.boundingBox();
    await tap(card, "more8", "b1");
    expect((await row.boundingBox()).y).toBeCloseTo(before.y, 0);
  });

  test("details at the lower edge come into view", async ({ card }) => {
    await card.mount("waipu-guide-card", {}, hass({}, { guide: many }));
    await card.page.setViewportSize({ width: 500, height: 600 });
    const view = await card.get(".scroller").boundingBox();
    const rows = await card.get(".grow").evaluateAll((all) => all.map((el) => [el.dataset.sid, el.getBoundingClientRect().bottom]));
    const [last] = rows.filter(([, bottom]) => bottom <= view.y + view.height).pop();
    await tap(card, last, "b1");
    const details = await card.get(".detail").boundingBox();
    expect(details.y + details.height).toBeLessThanOrEqual(view.y + view.height);
  });

  test("back on the page it opens on now again", async ({ card, page }) => {
    await card.mount("waipu-guide-card", {}, hass({}, { guide: many }));
    const start = await place(card);
    await scroll(card, 700, 400);
    await page.evaluate(() => {
      const element = document.querySelector("waipu-guide-card");
      element.remove();
      document.body.append(element);
    });
    await expect.poll(() => place(card)).toEqual(start);
  });
});

// However a state is reached, it looks like a fresh start: nothing is left over from the one before.
const FORTH = [
  ["waipu-card", {}, Object.values(TV).map((player) => ({ player })).concat({ recordings: RUNNING }, NEXT)],
  ["waipu-card", { mode: "row" }, Object.values(TV).map((player) => ({ player })).concat({ recordings: RUNNING })],
  ["waipu-channels-card", {}, [NEXT, { player: TV.off }, { player: TV.unavailable }, { recordings: RUNNING }]],
  ["waipu-recordings-card", { tab: "available" }, [
    { recordings: RUNNING }, { recordings: recordings([]) },
    { recordings: recordings([recording("show4", "Garden Show", "RECORDING", -5, { series_id: "garden" }), ...RECORDINGS].reverse()) },
  ]],
  ["waipu-guide-card", {}, [{ player: TV.off }, { reminders: reminders([]) }]],
  ["waipu-reminders-card", {}, [{ reminders: reminders([]) }, { reminders: reminders(REMINDERS.map((r) => ({ ...r, enabled: !r.enabled, next: r.next ? null : at(5) })), []) }]],
  ["waipu-channel-row", {}, [NEXT, { player: TV.unavailable }]],
];
for (const [type, config, all] of FORTH) {
  test(`${type} ${config.mode || ""}: nothing is left over from another state`, async ({ card, page }) => {
    const html = () => page.evaluate((name) => document.querySelector(name).shadowRoot.innerHTML, type);
    for (const changes of all) {
      await card.mount(type, config, hass(changes));
      const fresh = await html();
      await card.mount(type, config, hass());
      await card.set(hass(changes).states);
      expect(await html()).toBe(fresh);
    }
  });
}

test("styles that card-mod adds to the card stay", async ({ card, page }) => {
  await card.mount("waipu-card", {}, hass());
  await page.evaluate(() => {
    const { shadowRoot } = document.querySelector("waipu-card");
    for (const place of [shadowRoot, shadowRoot.querySelector("ha-card")]) place.append(document.createElement("card-mod"));
  });
  await card.expectKept("card-mod", states(NEXT));
  await expect(card.get(".title")).toHaveText("Two-Parter");
});
