// A made-up TV with three channels, as the integration describes it, on a Wednesday at 19:10.
const bench = require("card-tests");

const NOW = Date.parse("2026-01-07T19:10:00Z");
const at = (minutes) => new Date(NOW + minutes * 60000).toISOString();
const DAY = 24 * 60;

const ENTITIES = {
  player: ["media_player.demo_tv"],
  recordings: ["sensor.demo_recordings", "all_recordings"],
  reminders: ["sensor.demo_reminders", "reminders"],
  one_now: ["sensor.demo_one_now", "now"],
  one_next: ["sensor.demo_one_next", "next"],
  two_now: ["sensor.demo_two_now", "now"],
  two_next: ["sensor.demo_two_next", "next"],
  three_now: ["sensor.demo_three_now", "now"],
};
const PLAYER = ENTITIES.player[0];
const FEATURES = { pause: 1, seek: 2, previous: 16, next: 32, on: 128, off: 256, play: 16384 };
const features = (...without) =>
  Object.entries(FEATURES).reduce((sum, [name, bit]) => (without.includes(name) ? sum : sum + bit), 0);

const program = (station_id, program_id, state, start, stop, more) => ({
  state,
  attributes: { station_id, program_id, start_time: at(start), stop_time: at(stop), ...more },
});
const recording = (recording_id, title, status, date, more) => ({
  recording_id, title, status, date: at(date), station_id: "one", image: null, is_new: false, ...more,
});

const RECORDINGS = [
  recording("film", "Night Train", "FINISHED", -2 * DAY, { is_new: true, episode_title: "Last Stop", image: "/picture/film.png" }),
  recording("show3", "Garden Show", "FINISHED", -3 * DAY, { series_id: "garden", season: 2, episode: 3, is_new: true, description: "Roses." }),
  recording("show2", "Garden Show", "FINISHED", -10 * DAY, { series_id: "garden", episode: 2, episode_title: "Trees", position_percentage: 40 }),
  recording("seen", "Old Movie", "FINISHED", -20 * DAY, { fully_watched: true }),
  recording("later", "Harbour News", "SCHEDULED", 2 * DAY),
  recording("soon", "Quiz Night", "SCHEDULED", 20, { station_id: "two" }),
];
const REMINDERS = [
  { id: "off", kind: "schedule", station_id: "one", station: "Demo One", time: "06:00", days: ["sat", "sun"], once: true, switch: true, enabled: false, next: null },
  { id: "series", kind: "series", station_id: "one", station: "Demo One", series_id: "cook", title: "Cooking Club", switch: true, enabled: true, next: at(DAY) },
  { id: "daily", kind: "schedule", station_id: "two", station: "Demo Two", time: "20:10", days: ["mon", "wed", "fri"], switch: false, enabled: true, next: at(60) },
];
const UPCOMING = [
  { reminder_id: "daily", title: "Evening Film", start: at(60), switch: false, skipped: false },
  { reminder_id: "series", title: "Cooking Club", start: at(DAY), switch: true, skipped: true },
  { reminder_id: "series", title: "Cooking Club", start: at(2 * DAY), switch: true, skipped: false },
];

const LIVE = {
  player: {
    state: "playing",
    attributes: {
      friendly_name: "Demo TV",
      supported_features: features(),
      channels: [
        { id: "one", name: "Demo One", logo: "/logo/one.png" },
        { id: "two", name: "Demo Two", logo: null },
        { id: "three", name: "Demo Three with a rather long name", logo: null },
      ],
      station_id: "one",
      source: "Live-TV",
      media_title: "Cooking Club",
      media_series_title: "Demo One",
      episode_title: "Soup",
      start_time: at(-10),
      stop_time: at(20),
      entity_picture: "/picture/cooking.png",
      recordable: true,
      restart_available: true,
      target_android_tv: "media_player.demo_box",
    },
  },
  recordings: { state: RECORDINGS.length, attributes: { recordings: RECORDINGS } },
  reminders: { state: REMINDERS.length, attributes: { reminders: REMINDERS, upcoming: UPCOMING } },
  one_now: program("one", "one-now", "Cooking Club", -10, 20, { series_id: "cook", description: "Soup for everyone." }),
  one_next: program("one", "one-next", "Harbour News", 20, 35),
  two_now: program("two", "two-now", "Two-Parter", -40, 20),
  two_next: program("two", "two-next", "Two-Parter", 20, 80, { episode_title: "Second part", series_id: "cook" }),
  three_now: program("three", "three-now", "Silent Hills", -5, 55, { recording_forbidden: true }),
};

const NOTHING = Object.fromEntries(
  ["station_id", "source", "media_title", "media_series_title", "episode_title", "start_time", "stop_time", "entity_picture",
    "recordable", "restart_available"].map((name) => [name, undefined])
);
const IN_FILE = { media_duration: 3600, media_position: 600, media_position_updated_at: at(-1) };
const ALL_GONE = Object.fromEntries(Object.keys(LIVE.player.attributes).map((name) => [name, undefined]));
// What else the TV can do, as changes of the player from LIVE.
const TV = {
  live: { attributes: {} },
  behind: { attributes: { timeshift_seconds: 300, timeshift_minutes: 5 } },
  paused: { state: "paused", attributes: { timeshift_seconds: 300, timeshift_minutes: 5 } },
  recording: { attributes: { ...NOTHING, ...IN_FILE, recording_id: "film", source: "Recording", media_title: "Night Train" } },
  library: { attributes: { ...NOTHING, ...IN_FILE, source: "Library", media_title: "Silent Hills" } },
  unknown: { attributes: NOTHING },
  idle: { state: "idle", attributes: NOTHING },
  off: { state: "off", attributes: NOTHING },
  unavailable: { state: "unavailable", attributes: ALL_GONE },
};

const recordings = (list) => ({ state: list.length, attributes: { recordings: list } });
const reminders = (list, upcoming = []) => ({ state: list.length, attributes: { reminders: list, upcoming } });
// "Cooking Club" is being recorded
const RUNNING = recordings([recording("running", "Cooking Club", "RECORDING", -10, { is_new: true, station_id: "one" }), ...RECORDINGS]);

const show = (id, title, start, stop, more) => ({
  id, title, start: at(start), stop: at(stop), episode_title: null, series_id: null, recordable: true, recording: null, recording_id: null, ...more,
});
const GUIDE = {
  now: at(0), start: at(-30), end: at(360), dvr: true,
  stations: [
    { id: "one", name: "Demo One", logo: "/logo/one.png", programs: [
      show("a0", "Morning Talk", -50, -10),
      show("a1", "Cooking Club", -10, 20, { series_id: "cook", episode_title: "Soup" }),
      show("a2", "Harbour News", 20, 35, { series_id: "news" }),
      show("a3", "Night Train", 35, 125),
    ] },
    { id: "two", name: "Demo Two", logo: null, programs: [
      show("b1", "Two-Parter", -40, 20, { recording: "RECORDING", recording_id: "running" }),
      show("b2", "Quiz Night", 20, 80, { recording: "SCHEDULED", recording_id: "soon" }),
    ] },
    { id: "three", name: "Demo Three", logo: null, programs: [show("c1", "Silent Hills", -5, 55, { recordable: false })] },
  ],
};

const id = (key) => ENTITIES[key][0];
// { player: … } -> { "media_player.demo_tv": … } with a new time stamp each time, as from Home Assistant
let updates = 0;
const states = (changes) =>
  Object.fromEntries(
    Object.entries(changes).map(([key, value]) => [id(key), value && { ...value, last_updated: `update ${++updates}` }])
  );
// The home with some entities changed; null leaves one out.
const hass = (changes = {}, more = {}) => {
  const all = { ...LIVE };
  for (const [key, value] of Object.entries(changes))
    all[key] = value && { ...LIVE[key], ...value, attributes: { ...LIVE[key].attributes, ...value.attributes } };
  const there = Object.keys(all).filter((key) => all[key]);
  return {
    states: states(Object.fromEntries(there.map((key) => [key, all[key]]))),
    entities: Object.fromEntries(
      there.map((key) => [id(key), { entity_id: id(key), platform: "waipu", translation_key: ENTITIES[key][1] ?? null }])
    ),
    guide: GUIDE,
    ...more,
  };
};

const CARDS = ["waipu-card", "waipu-channels-card", "waipu-recordings-card", "waipu-guide-card", "waipu-reminders-card", "waipu-channel-row"];

// The time stands still at NOW until page.clock moves it. Two things more than the bench:
// the guide comes over `connection`, and with `waiting: true` actions wait in `calling`
// until the test lets them succeed with calling[0].done() or fail with calling[0].fail(new Error("…")).
const test = bench.test.extend({
  timezoneId: "UTC",
  locale: "en-US",
  card: async ({ card, page }, use) => {
    await page.clock.install({ time: NOW - 60000 });
    await page.clock.pauseAt(NOW);
    await page.evaluate(() => {
      const { mount } = window.bench;
      window.bench.mount = (type, config, { guide, waiting, ...data }) => {
        window.guide = guide;
        const connection = {
          sendMessagePromise: async ({ type: asked }) => {
            if (asked !== "waipu/guide") throw new Error(`no answer for ${asked}`);
            if (window.guide?.error) throw new Error(window.guide.error);
            return window.guide || new Promise(() => {});
          },
        };
        window.calling = [];
        const callService = () => new Promise((done, fail) => window.calling.push({ done, fail }));
        return mount(type, config, { ...data, connection, ...(waiting && { callService }) });
      };
    });
    await use(card);
  },
});

module.exports = {
  ...bench, test, CARDS, DAY, GUIDE, LIVE, PLAYER, RECORDINGS, REMINDERS, RUNNING, TV, UPCOMING,
  at, features, hass, id, recording, recordings, reminders, states,
};
