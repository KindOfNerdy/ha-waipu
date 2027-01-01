// Every control sends exactly the right command.
const { test, expect, GUIDE, PLAYER, REMINDERS, RUNNING, TV, at, features, hass, id, reminders, states } = require("./tv");

const act = (name, more = "") => `[data-act='${name}']${more}`;
const of = (name, entry) => act(name, `[data-id='${entry}']`);
const program = (pid) => `[data-pid='${pid}']`;
const seconds = Date.parse(at(0)) / 1000;
const entity_id = PLAYER;
const play = (media_content_type, media_content_id) => ["media_player.play_media", { entity_id, media_content_type, media_content_id }];

// [what, changes from live TV, what is tapped one after the other, the one action that follows]
const CASES = {
  "waipu-card": [
    ["power off", {}, [act("power")], "media_player.turn_off", { entity_id }],
    ["power on", { player: TV.off }, [act("power")], "media_player.turn_on", { entity_id }],
    ["previous channel", {}, [act("previous")], "media_player.media_previous_track", { entity_id }],
    ["next channel", {}, [act("next")], "media_player.media_next_track", { entity_id }],
    ["pause", {}, [act("pause")], "media_player.media_pause", { entity_id }],
    ["play", { player: TV.paused }, [act("play")], "media_player.media_play", { entity_id }],
    ["back, live", {}, [act("back")], "media_player.media_seek", { entity_id, seek_position: seconds - 30 }],
    ["back, behind live", { player: TV.behind }, [act("back")], "media_player.media_seek", { entity_id, seek_position: seconds - 330 }],
    ["forward, behind live", { player: TV.behind }, [act("forward")], "media_player.media_seek", { entity_id, seek_position: seconds - 270 }],
    // playing since a minute ago from 600 s
    ["back in a recording", { player: TV.recording }, [act("back")], "media_player.media_seek", { entity_id, seek_position: 630 }],
    ["forward in the library", { player: TV.library }, [act("forward")], "media_player.media_seek", { entity_id, seek_position: 690 }],
    ["back at the beginning", { player: { ...TV.recording, attributes: { ...TV.recording.attributes, media_position: 0, media_position_updated_at: null } } },
      [act("back")], "media_player.media_seek", { entity_id, seek_position: 0 }],
    ["forward at the end", { player: { ...TV.recording, attributes: { ...TV.recording.attributes, media_position: 3550 } } },
      [act("forward")], "media_player.media_seek", { entity_id, seek_position: 3600 }],
    ["from the start", {}, [act("restart")], "waipu.restart_program", {}],
    ["record", {}, [act("record")], "waipu.create_recording", {}],
    ["stop recording", { recordings: RUNNING }, [act("stop_record")], "waipu.stop_recording", {}],
  ],
  "waipu-channels-card": [
    ["switch", {}, [of("tune", "two")], ...play("channel", "two")],
    ["record what is on", {}, [of("toggle", "one"), of("record", "one")], "waipu.create_recording", { station_id: "one", program_id: "one-now" }],
    ["record what comes next", {}, [of("toggle", "one"), of("record_next", "one")], "waipu.create_recording", { station_id: "one", program_id: "one-next" }],
    ["record the series", {}, [of("toggle", "one"), of("record_series", "one")], "waipu.create_serial_recording", { station_id: "one", program_id: "one-now" }],
    ["stop recording", { recordings: RUNNING }, [of("stop_record", "one")], "waipu.stop_recording", { recording_id: "running" }],
    ["details", {}, [of("toggle", "one"), of("details", "one")], "waipu.open_program_on_android_tv", { station_id: "one", program_id: "one-now" }],
    ["remind", {}, [of("toggle", "one"), of("remind_next", "one")], "waipu.add_reminder", { station_id: "one", program_id: "one-next" }],
    ["remove the reminder",
      { reminders: { attributes: { reminders: [{ id: "mine", kind: "program", program_id: "two-next", station_id: "two", enabled: true }] } } },
      [of("toggle", "two"), of("remind_remove", "two")], "waipu.remove_reminder", { reminder_id: "mine" }],
  ],
  "waipu-recordings-card": [
    ["play", {}, [of("play", "film")], ...play("waipu_recording", "film")],
    ["play an episode", {}, [act("tab", "[data-tab='available']"), `.main-tap${of("group", "s:garden")}`, of("play", "show2")], ...play("waipu_recording", "show2")],
    ["stop", { recordings: RUNNING }, [of("stop", "running")], "waipu.stop_recording", { recording_id: "running" }],
    ["delete on the second tap", {}, [of("delete", "film"), of("delete", "film")], "waipu.delete_recording", { recording_id: "film" }],
    ["cancel a planned one on the second tap", {}, [act("tab", "[data-tab='planned']"), of("delete", "soon"), of("delete", "soon")],
      "waipu.delete_recording", { recording_id: "soon" }],
  ],
  "waipu-guide-card": [
    ["watch", {}, [program("a1"), act("watch")], ...play("waipu_program", "one/a1")],
    ["details", {}, [program("a1"), act("details")], "waipu.open_program_on_android_tv", { station_id: "one", program_id: "a1" }],
    ["record", {}, [program("a3"), act("record")], "waipu.create_recording", { station_id: "one", program_id: "a3" }],
    ["record the series", {}, [program("a2"), act("record_series")], "waipu.create_serial_recording", { station_id: "one", program_id: "a2" }],
    ["cancel on the second tap", {}, [program("b2"), act("cancel"), act("cancel")], "waipu.delete_recording", { recording_id: "soon" }],
    ["remind", {}, [program("a2"), act("remind")], "waipu.add_reminder", { station_id: "one", program_id: "a2" }],
    ["remind of the series", {}, [program("a2"), act("remind_series")], "waipu.add_reminder", { station_id: "one", program_id: "a2", series: true }],
    ["remove the reminder",
      { reminders: { attributes: { reminders: [{ id: "mine", kind: "series", series_id: "news", station_id: "one", enabled: true }] } } },
      [program("a2"), act("remind_remove")], "waipu.remove_reminder", { reminder_id: "mine" }],
  ],
  "waipu-reminders-card": [
    ["switch off", {}, [of("enabled", "daily")], "waipu.update_reminder", { reminder_id: "daily", enabled: false }],
    ["switch on", {}, [of("enabled", "off")], "waipu.update_reminder", { reminder_id: "off", enabled: true }],
    ["only remind", {}, [of("toggle_open", "series"), of("switch", "series")], "waipu.update_reminder", { reminder_id: "series", switch: false }],
    ["switch at the start", {}, [of("toggle_open", "daily"), of("switch", "daily")], "waipu.update_reminder", { reminder_id: "daily", switch: true }],
    ["skip once", {}, [of("toggle_open", "daily"), of("skip", "daily")], "waipu.update_reminder", { reminder_id: "daily", skip_next: true }],
    ["do not skip", {}, [of("toggle_open", "series"), of("skip", "series")], "waipu.update_reminder", { reminder_id: "series", skip_next: false }],
    ["delete on the second tap", {}, [of("toggle_open", "off"), of("delete", "off"), of("delete", "off")], "waipu.remove_reminder", { reminder_id: "off" }],
  ],
};
for (const [type, cases] of Object.entries(CASES)) {
  for (const [name, changes, taps, service, data] of cases) {
    test(`${type}: ${name}`, async ({ card }) => {
      await card.mount(type, {}, hass(changes));
      for (const selector of taps) {
        expect(await card.calls()).toEqual([]);
        await card.get(selector).click();
      }
      expect(await card.calls()).toEqual([{ service, data }]);
    });
  }
}

for (const type of ["waipu-card", "waipu-channel-row"]) {
  test(`${type}: the channel picker switches`, async ({ card }) => {
    await card.mount(type, {}, hass());
    await expect(card.get("select")).toHaveValue("one");
    await card.get("select").selectOption("two");
    expect(await card.calls()).toEqual([{ service: "media_player.play_media", data: play("channel", "two")[1] }]);
    await card.set(states({ player: { attributes: { station_id: "two" } } }));
    await expect(card.get("select")).toHaveValue("two");
  });
}

test("waipu-reminders-card: a schedule is saved as it was filled in", async ({ card }) => {
  await card.mount("waipu-reminders-card", {}, hass());
  await card.get(act("new")).click();
  await card.get("[data-field='hour']").selectOption("07");
  await card.get("[data-field='minute']").selectOption("05");
  await card.get("[data-field='station_id']").selectOption("two");
  await card.get(act("day", "[data-day='sat']")).click();
  await card.get(act("day", "[data-day='sun']")).click();
  await card.get("[data-field='switch']").uncheck();
  await card.get("[data-field='once']").check();
  await card.get(act("form_save")).click();
  const days = ["mon", "tue", "wed", "thu", "fri"];
  expect(await card.calls()).toEqual([
    { service: "waipu.add_reminder", data: { station_id: "two", time: "07:05", days, once: true, switch: false } },
  ]);
  await expect(card.get(".form")).toHaveCount(0);
});

test("waipu-reminders-card: no schedule without a day, and cancelling sends nothing", async ({ card }) => {
  await card.mount("waipu-reminders-card", {}, hass());
  await card.get(act("new")).click();
  for (const day of await card.get(act("day")).all()) await day.click();
  await expect(card.get(act("form_save"))).toBeDisabled();
  await card.get(act("form_cancel")).click();
  await expect(card.get(".form")).toHaveCount(0);
  expect(await card.calls()).toEqual([]);
});

const CONFIRMED = [
  ["waipu-recordings-card", [], of("delete", "film")],
  ["waipu-guide-card", [program("b2")], act("cancel")],
  ["waipu-reminders-card", [of("toggle_open", "off")], of("delete", "off")],
];
for (const [type, before, selector] of CONFIRMED) {
  test(`${type}: the second tap has to come within four seconds`, async ({ card, page }) => {
    await card.mount(type, {}, hass());
    for (const first of before) await card.get(first).click();
    await card.get(selector).click();
    await expect(card.get(".confirm")).toHaveCount(1);
    await page.clock.runFor(4000);
    await expect(card.get(".confirm")).toHaveCount(0);
    await card.get(selector).click();
    expect(await card.calls()).toEqual([]);
  });
}

for (const [type, before, selector] of CONFIRMED) {
  test(`${type}: a held Enter key does not confirm itself`, async ({ card, page }) => {
    await card.mount(type, {}, hass());
    for (const first of before) await card.get(first).click();
    await card.get(selector).focus();
    for (let i = 0; i < 3; i++) await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    await expect(card.get(".confirm")).toHaveCount(1);
    expect(await card.calls()).toEqual([]);
    await page.keyboard.press("Enter");
    expect(await card.calls()).toHaveLength(1);
  });
}

test("waipu-guide-card: the question is about one program only", async ({ card }) => {
  const guide = structuredClone(GUIDE);
  Object.assign(guide.stations[0].programs[2], { recording: "SCHEDULED", recording_id: "news" });
  await card.mount("waipu-guide-card", {}, hass({}, { guide }));
  await card.get(program("b2")).click();
  await card.get(act("cancel")).click();
  await card.get(program("a2")).click();
  await expect(card.get(".confirm")).toHaveCount(0);
  await card.get(act("cancel")).click();
  expect(await card.calls()).toEqual([]);
  await card.get(act("cancel")).click();
  expect(await card.calls()).toEqual([{ service: "waipu.delete_recording", data: { recording_id: "news" } }]);
});

for (const [name, type, selector, changes, service, data] of [
  ["pause became play", "waipu-card", act("play"), { player: TV.paused }, "media_player.media_play", { entity_id }],
  ["off became on", "waipu-card", act("power"), { player: TV.off }, "media_player.turn_on", { entity_id }],
  ["a switch was switched", "waipu-reminders-card", of("enabled", "daily"),
    { reminders: reminders(REMINDERS.map((r) => ({ ...r, enabled: !r.enabled }))) }, "waipu.update_reminder", { reminder_id: "daily", enabled: true }],
]) {
  test(`${type}: ${name} while it was pressed: nothing is sent, by keyboard it is`, async ({ card, page }) => {
    await card.mount(type, {}, hass());
    await card.get(selector.replace("play", "pause")).hover();
    await page.mouse.down();
    await card.set(states(changes));
    await page.mouse.up();
    expect(await card.calls()).toEqual([]);
    await card.get(selector).press("Enter");
    expect(await card.calls()).toEqual([{ service, data }]);
  });
}

test.describe("row", () => {
  const point = { position: { x: 80, y: 10 } };

  test("a tap opens the details, by keyboard too, the button does only its own", async ({ card }) => {
    await card.mount("waipu-card", { mode: "row" }, hass());
    const more = [{ type: "hass-more-info", detail: { entityId: id("player") } }];
    await card.get(".row").click(point);
    expect(await card.events()).toEqual(more);
    await card.get(".row").press("Enter");
    expect(await card.events()).toEqual(more);
    await card.get(act("pause")).click();
    expect(await card.events()).toEqual([]);
    expect(await card.calls()).toEqual([{ service: "media_player.media_pause", data: { entity_id } }]);
  });

  for (const [name, tap_action, calls, events] of [
    ["an action", { action: "perform-action", perform_action: "light.toggle", data: { a: 1 } }, [{ service: "light.toggle", data: { a: 1 } }], []],
    ["another page", { action: "navigate", navigation_path: "/demo" }, [], [{ type: "location-changed", detail: { replace: false } }]],
    ["nothing", { action: "none" }, [], []],
  ]) {
    test(`a tap does what is set: ${name}`, async ({ card }) => {
      await card.mount("waipu-card", { mode: "row", tap_action }, hass());
      await card.get(".row").click(point);
      expect(await card.calls()).toEqual(calls);
      expect(await card.events()).toEqual(events);
    });
  }

  for (const [name, changes, selector, service] of [
    ["play", { player: TV.paused }, act("play"), "media_play"],
    ["on", { player: TV.off }, act("power"), "turn_on"],
    ["off, if it cannot pause", { player: { attributes: { supported_features: features("pause") } } }, act("power"), "turn_off"],
  ]) {
    test(`its button: ${name}`, async ({ card }) => {
      await card.mount("waipu-card", { mode: "row" }, hass(changes));
      await expect(card.get("button")).toHaveCount(1);
      await card.get(selector).click();
      expect(await card.calls()).toEqual([{ service: `media_player.${service}`, data: { entity_id } }]);
    });
  }
});
