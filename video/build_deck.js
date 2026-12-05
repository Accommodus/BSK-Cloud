const pptxgen = require("pptxgenjs");
const React = require("react");
const RDS = require("react-dom/server");
const sharp = require("sharp");
const fa = require("react-icons/fa");
const fs = require("fs");
const path = require("path");
const { applyTheme } = require(process.env.SKILL + "/scripts/apply_theme.js");

const OUT = process.argv[2];
const SCRIPT = fs.readFileSync(process.argv[3], "utf8");
const TL = JSON.parse(fs.readFileSync(process.argv[4], "utf8"));

// palette: deep space navy, thruster orange, signal teal
const NAVY = "0B1D3A", NAVY2 = "16305C", ORANGE = "F47230", TEAL = "1FA6A0", INK = "1B2333",
      MUTED = "5D6779", LIGHT = "F3F5F9", CARD = "FFFFFF", LINE = "D6DCE6", ICE = "C9D8F0";
const THEME = { name: "BSK-Cloud", headFontFace: "Calibri", bodyFontFace: "Calibri",
  colors: { dk1: INK, lt1: "FFFFFF", dk2: NAVY, lt2: LIGHT, accent1: ORANGE, accent2: TEAL, accent3: NAVY2,
            accent4: "F2A600", accent5: "257DE0", accent6: MUTED, hlink: "257DE0", folHlink: "6D2E46" } };

// notes from script.md: "### Slide N: ..." sections
const notes = {};
SCRIPT.split(/^### /m).slice(1).forEach(sec => {
  const m = sec.match(/^Slide (\d+)/); if (!m) return;
  notes[+m[1]] = sec.split("\n").slice(1).join("\n").trim();
});

async function icon(name, color, size = 256) {
  const svg = RDS.renderToStaticMarkup(React.createElement(fa[name], { color: "#" + color, size }));
  const buf = await sharp(Buffer.from(svg)).png().toBuffer();
  return "image/png;base64," + buf.toString("base64");
}

(async () => {
  const pres = new pptxgen();
  pres.layout = "LAYOUT_WIDE"; // 13.33 x 7.5
  pres.author = "Cannon Whitney";
  pres.title = "BSK-Cloud: Spacecraft Simulation as a Service";
  pres.theme = { headFontFace: "Calibri", bodyFontFace: "Calibri" };

  pres.defineSlideMaster({ title: "CONTENT", background: { color: LIGHT },
    objects: [{ text: { text: "BSK-Cloud  ·  Cannon Whitney", options: { x: 0.6, y: 7.0, w: 6, h: 0.3, fontSize: 10, color: MUTED } } }],
    slideNumber: { x: 12.2, y: 7.0, w: 0.6, h: 0.3, fontSize: 10, color: MUTED, align: "right" } });
  pres.defineSlideMaster({ title: "DARK", background: { color: NAVY } });

  let n = 0;
  const add = (master = "CONTENT") => { n++; const s = pres.addSlide({ masterName: master }); if (notes[n]) s.addNotes(notes[n]); return s; };
  const title = (s, t, sub) => {
    s.addText(t, { x: 0.6, y: 0.35, w: 12.1, h: 0.8, fontSize: 36, bold: true, color: NAVY, margin: 0, isTextBox: true });
    if (sub) s.addText(sub, { x: 0.6, y: 1.1, w: 12.1, h: 0.45, fontSize: 16, color: MUTED, italic: true, margin: 0, isTextBox: true });
  };
  const card = (s, x, y, w, h, fill = CARD) => s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w, h, rectRadius: 0.12,
    fill: { color: fill }, line: { color: LINE, width: 0.75 }, shadow: { type: "outer", color: "000000", opacity: 0.08, blur: 6, offset: 2, angle: 90 } });
  const badge = async (s, x, y, d, ic, bg = ORANGE) => {
    s.addShape(pres.shapes.OVAL, { x, y, w: d, h: d, fill: { color: bg }, line: { color: bg } });
    s.addImage({ data: await icon(ic, "FFFFFF"), x: x + d * 0.25, y: y + d * 0.25, w: d * 0.5, h: d * 0.5 });
  };
  const txt = (s, t, o) => s.addText(t, Object.assign({ isTextBox: true, margin: 0, color: INK, fontSize: 15, valign: "top" }, o));

  // 1 ─ title
  {
    const s = add("DARK");
    s.addImage({ data: await icon("FaSatellite", ORANGE), x: 9.4, y: 1.6, w: 3.0, h: 3.0 });
    txt(s, "BSK-Cloud", { x: 0.8, y: 1.9, w: 8.5, h: 1.2, fontSize: 60, bold: true, color: "FFFFFF" });
    txt(s, "Spacecraft simulation as a service, built on Basilisk", { x: 0.8, y: 3.1, w: 8.5, h: 0.6, fontSize: 24, color: ICE });
    txt(s, [{ text: "Cannon Whitney", options: { bold: true, color: ORANGE } }, { text: "   ·   individual project", options: { color: "FFFFFF" } }],
      { x: 0.8, y: 4.4, w: 8.5, h: 0.5, fontSize: 20 });
    txt(s, "Final project  ·  December 2026  ·  github.com/Accommodus/BSK-Cloud", { x: 0.8, y: 6.5, w: 10, h: 0.4, fontSize: 14, color: ICE });
  }

  // 2 ─ idea
  {
    const s = add(); title(s, "The idea", "Basilisk is powerful, but it runs one scenario at a time on your own machine");
    card(s, 0.6, 1.8, 5.6, 4.9, "E9EDF4");
    txt(s, "Today", { x: 0.95, y: 2.05, w: 5, h: 0.4, fontSize: 20, bold: true, color: MUTED });
    const today = [["FaDownload", "Install the framework locally"], ["FaCode", "Write a Python script for every scenario"], ["FaHourglassHalf", "Run simulations one at a time"], ["FaLayerGroup", "Design studies need hundreds of Monte Carlo runs"]];
    for (let i = 0; i < today.length; i++) { await badge(s, 0.95, 2.65 + i * 0.95, 0.6, today[i][0], MUTED); txt(s, today[i][1], { x: 1.75, y: 2.65 + i * 0.95, w: 4.2, h: 0.6, fontSize: 16, valign: "middle" }); }
    card(s, 6.6, 1.8, 6.1, 4.9);
    txt(s, "With BSK-Cloud", { x: 6.95, y: 2.05, w: 5, h: 0.4, fontSize: 20, bold: true, color: ORANGE });
    const bsk = [["FaGlobe", "Describe a scenario in a web form, REST API or Python client"], ["FaServer", "Runs on a pool of containerized workers"], ["FaChartLine", "Interactive plots, Parquet telemetry, Vizard 3D replay"], ["FaSitemap", "One request fans out into a whole sweep or Monte Carlo study"]];
    for (let i = 0; i < bsk.length; i++) { await badge(s, 6.95, 2.65 + i * 0.95, 0.6, bsk[i][0]); txt(s, bsk[i][1], { x: 7.75, y: 2.65 + i * 0.95, w: 4.7, h: 0.6, fontSize: 16, valign: "middle" }); }
  }

  // 3 ─ goals
  {
    const s = add(); title(s, "Goals and what I accomplished", "The physics comes from Basilisk; the work is the distributed system around it");
    const g = [["FaPlay", "Submit and view", "Web UI and API run scenarios end to end: plots, telemetry, Vizard file"],
               ["FaSitemap", "Fan-out", "200-run Monte Carlo sweeps split into jobs, run in parallel, summarized"],
               ["FaTachometerAlt", "Scale", "3.77× faster with 4 workers than with 1, on a 4-core machine"],
               ["FaShieldAlt", "Fault tolerance", "Worker kills, broker restarts, Redis wipes: every job exactly one result"]];
    for (let i = 0; i < 4; i++) {
      const x = 0.6 + (i % 2) * 6.25, y = 1.85 + Math.floor(i / 2) * 2.5;
      card(s, x, y, 5.95, 2.2); await badge(s, x + 0.35, y + 0.4, 0.85, g[i][0], i % 2 ? TEAL : ORANGE);
      txt(s, g[i][1], { x: x + 1.5, y: y + 0.35, w: 4.2, h: 0.5, fontSize: 22, bold: true, color: NAVY });
      txt(s, g[i][2], { x: x + 1.5, y: y + 0.95, w: 4.2, h: 1.1, fontSize: 16 });
      txt(s, "✓ met", { x: x + 4.6, y: y + 0.4, w: 1.1, h: 0.4, fontSize: 14, bold: true, color: TEAL, align: "right" });
    }
  }

  // 4 ─ components
  {
    const s = add(); title(s, "Software and hardware components", "Seven datacenter building blocks, each holding a different kind of state");
    const c = [["FaSatellite", "Simulation", "Basilisk 2.12", "Orbit and attitude dynamics, wheels, flight software"],
      ["FaCode", "API", "FastAPI + Pydantic", "Validation, sweeps, quotas, status, signed links, web UI"],
      ["FaFileCode", "Encoding", "Protobuf · JSON · Parquet", "Queue messages, public API, telemetry files"],
      ["FaExchangeAlt", "Message queue", "RabbitMQ 3.13", "Durable queues, acks, priorities, dead-letter queues"],
      ["FaDatabase", "Database", "PostgreSQL 16", "Users, sweeps, jobs, results, every attempt"],
      ["FaBolt", "Key-value store", "Redis 7", "Live status, completion sets, counters, rate limits"],
      ["FaArchive", "Storage service", "S3 API (SeaweedFS)", "Output files, downloaded with signed URLs"],
      ["FaDocker", "Containers", "Docker + Compose", "API, workers, reconciler and every store"],
      ["FaMicrochip", "Hardware", "1 VM · 4 vCPU · 15 GB", "Each worker container: 1 CPU, 1.5 GB"]];
    for (let i = 0; i < 9; i++) {
      const x = 0.6 + (i % 3) * 4.1, y = 1.75 + Math.floor(i / 3) * 1.7;
      card(s, x, y, 3.9, 1.5); await badge(s, x + 0.25, y + 0.3, 0.7, c[i][0], i === 8 ? MUTED : (i % 2 ? TEAL : ORANGE));
      txt(s, c[i][1], { x: x + 1.15, y: y + 0.18, w: 2.6, h: 0.3, fontSize: 12, bold: true, color: MUTED });
      txt(s, c[i][2], { x: x + 1.15, y: y + 0.45, w: 2.65, h: 0.35, fontSize: 16, bold: true, color: NAVY });
      txt(s, c[i][3], { x: x + 1.15, y: y + 0.82, w: 2.65, h: 0.6, fontSize: 12, color: INK });
    }
  }

  // 5 ─ architecture (native shapes)
  {
    const s = add(); title(s, "Architecture", "Clients talk only to the API; workers pull jobs from the queue");
    const box = (x, y, w, h, name, sub, fill = CARD, dash) => {
      s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w, h, rectRadius: 0.1, fill: { color: fill }, line: { color: dash ? MUTED : NAVY, width: 1.25, dashType: dash ? "dash" : "solid" } });
      s.addText([{ text: name, options: { bold: true, fontSize: 16, color: NAVY, breakLine: true } }, { text: sub, options: { fontSize: 11, color: MUTED } }],
        { x, y, w, h, align: "center", valign: "middle", isTextBox: true, margin: 2 });
    };
    const arrow = (x1, y1, x2, y2, dash) => s.addShape(pres.shapes.LINE, { x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1) || 0.001, h: Math.abs(y2 - y1) || 0.001,
      flipH: x2 < x1, flipV: y2 < y1, line: { color: dash ? MUTED : INK, width: 1.5, dashType: dash ? "dash" : "solid", endArrowType: "triangle" } });
    const seg = (x1, y1, x2, y2) => s.addShape(pres.shapes.LINE, { x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1) || 0.001, h: Math.abs(y2 - y1) || 0.001, line: { color: INK, width: 1.5 } });
    const step = (x, y, t) => { s.addShape(pres.shapes.OVAL, { x: x - 0.2, y: y - 0.2, w: 0.4, h: 0.4, fill: { color: ORANGE }, line: { color: "FFFFFF", width: 1 } });
      s.addText(t, { x: x - 0.3, y: y - 0.2, w: 0.6, h: 0.4, fontSize: 11, bold: true, color: "FFFFFF", align: "center", valign: "middle", isTextBox: true, margin: 0 }); };
    // state container
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 3.55, y: 4.25, w: 5.6, h: 1.85, rectRadius: 0.1, fill: { color: "E6ECF5" }, line: { color: LINE, width: 1 } });
    txt(s, "state", { x: 3.7, y: 4.3, w: 1, h: 0.3, fontSize: 11, italic: true, color: MUTED });
    box(3.85, 4.6, 2.4, 1.2, "PostgreSQL", "jobs · results · attempts");
    box(6.5, 4.6, 2.4, 1.2, "Redis", "status · completion sets");
    box(0.6, 2.35, 2.3, 1.3, "Clients", "web UI · CLI · Python");
    box(3.75, 2.35, 2.3, 1.3, "API", "FastAPI · quotas · sweeps");
    box(6.9, 2.35, 2.3, 1.3, "RabbitMQ", "work + dead-letter queues");
    box(10.25, 2.35, 2.45, 1.3, "Workers × N", "Basilisk · 1 vCPU each", "FFF1E8");
    box(10.25, 4.7, 2.45, 1.3, "Object storage", "S3 API · signed URLs");
    box(6.95, 1.0, 2.2, 0.85, "Reconciler", "repair loop", CARD, true);
    arrow(2.9, 3.0, 3.75, 3.0); arrow(6.05, 3.0, 6.9, 3.0); arrow(9.2, 3.0, 10.25, 3.0);
    arrow(4.9, 3.65, 4.9, 4.6); arrow(10.6, 3.65, 9.15, 4.6); arrow(11.47, 3.65, 11.47, 4.7);
    seg(11.47, 6.0, 11.47, 6.5); seg(1.75, 6.5, 11.47, 6.5); arrow(1.75, 6.5, 1.75, 3.65);
    arrow(8.05, 1.85, 8.05, 2.35, true);
    step(3.32, 3.0, "1"); step(4.9, 4.12, "2"); step(6.47, 3.0, "3"); step(9.72, 3.0, "4"); step(9.85, 4.15, "5,7"); step(11.47, 4.17, "6"); step(6.6, 6.5, "8");
  }

  // 6 ─ interactions
  {
    const s = add(); title(s, "How the components interact", "The life of one job");
    const st = [["Submit", "JSON + API key; Pydantic validates every run; quotas checked"], ["Record", "Job rows in PostgreSQL (one transaction); QUEUED in Redis"],
      ["Publish", "One protobuf SimJob per run, persistent, publisher confirms"], ["Consume", "Each worker holds at most one message (prefetch 1)"],
      ["Run", "Basilisk in a child process from a warm fork server, with a timeout"], ["Upload", "Telemetry, preview, plot, Vizard file to object storage"],
      ["Commit, then ack", "Result to PostgreSQL, job added to the sweep's Redis set, then ack"], ["Download", "Metrics + signed URLs; files come straight from storage"]];
    for (let i = 0; i < 8; i++) {
      const x = 0.6 + (i % 4) * 3.1, y = 1.8 + Math.floor(i / 4) * 2.55;
      card(s, x, y, 2.85, 2.25);
      s.addShape(pres.shapes.OVAL, { x: x + 0.25, y: y + 0.25, w: 0.6, h: 0.6, fill: { color: i % 2 ? TEAL : ORANGE }, line: { color: "FFFFFF" } });
      txt(s, String(i + 1), { x: x + 0.25, y: y + 0.25, w: 0.6, h: 0.6, fontSize: 20, bold: true, color: "FFFFFF", align: "center", valign: "middle" });
      txt(s, st[i][0], { x: x + 1.0, y: y + 0.3, w: 1.75, h: 0.5, fontSize: 18, bold: true, color: NAVY, valign: "middle" });
      txt(s, st[i][1], { x: x + 0.25, y: y + 1.0, w: 2.4, h: 1.15, fontSize: 14 });
    }
  }

  // 7 ─ exactly once
  {
    const s = add(); title(s, "Exactly-once results on at-least-once delivery");
    card(s, 0.6, 1.5, 4.3, 5.2, NAVY);
    await badge(s, 0.95, 1.9, 0.9, "FaRedo", ORANGE);
    txt(s, "Duplicates happen", { x: 0.95, y: 3.0, w: 3.7, h: 0.6, fontSize: 26, bold: true, color: "FFFFFF" });
    txt(s, "RabbitMQ redelivers a job if its worker dies before acknowledging. The effect of a job (one result, one count toward its sweep) must still happen exactly once.",
      { x: 0.95, y: 3.75, w: 3.7, h: 2.6, fontSize: 16, color: ICE });
    const m = [["FaSortAmountDown", "Order", "Upload → commit → acknowledge; outputs at keys derived from the job ID"],
      ["FaCheckDouble", "Conditional commit", "UPDATE … WHERE status is not terminal; result row keyed by job ID"],
      ["FaSkullCrossbones", "Attempt counter", "Charged before running: a crashing job is dead-lettered after 3 tries"],
      ["FaLayerGroup", "Idempotent fan-in", "Sweep progress is a Redis set via Lua, not INCR (peer feedback)"],
      ["FaTools", "Reconciler", "Republishes unpublished jobs, recovers aggregations, rebuilds Redis"],
      ["FaKey", "Quotas", "API keys, runs per sweep, active jobs, rate limits (peer feedback)"]];
    for (let i = 0; i < 6; i++) {
      const y = 1.5 + i * 0.88;
      await badge(s, 5.3, y + 0.08, 0.6, m[i][0], i % 2 ? TEAL : ORANGE);
      txt(s, [{ text: m[i][1] + "   ", options: { bold: true, color: NAVY, fontSize: 17 } }, { text: m[i][2], options: { fontSize: 15 } }], { x: 6.1, y, w: 6.6, h: 0.78, valign: "middle" });
    }
  }

  // 8 ─ testing
  {
    const s = add(); title(s, "Testing", "All 128 automated tests pass");
    card(s, 0.6, 1.8, 5.5, 4.9);
    txt(s, "128", { x: 0.9, y: 1.95, w: 3, h: 1.2, fontSize: 66, bold: true, color: ORANGE });
    txt(s, "automated tests", { x: 0.9, y: 3.05, w: 4, h: 0.4, fontSize: 18, color: MUTED });
    const t = [["110", "unit tests", "duplicate deliveries, lost acks, poison jobs, timeouts, reconciler repairs"], ["10", "physics tests", "against independent references"], ["8", "integration tests", "against the running stack, plus a scripted browser walk-through"]];
    for (let i = 0; i < 3; i++) {
      txt(s, t[i][0], { x: 0.9, y: 3.65 + i * 0.95, w: 1.0, h: 0.6, fontSize: 30, bold: true, color: TEAL });
      txt(s, [{ text: t[i][1], options: { bold: true, color: NAVY, breakLine: true } }, { text: t[i][2], options: { fontSize: 13, color: MUTED } }], { x: 2.0, y: 3.65 + i * 0.95, w: 3.9, h: 0.85, fontSize: 16 });
    }
    card(s, 6.5, 1.8, 6.2, 4.9);
    txt(s, "Physics checks", { x: 6.85, y: 2.0, w: 5, h: 0.45, fontSize: 20, bold: true, color: NAVY });
    const rows = [["Check", "Measured"], ["Kepler orbit, 2 periods", "0.76 m error"], ["Energy drift, 6000 s", "2.6 × 10⁻¹¹"], ["J2 nodal regression", "0.4 % off theory"],
      ["Drag decay at 400 km", "0.08 % off theory"], ["Attitude vs Basilisk's own example", "identical"]];
    s.addTable(rows.map((r, i) => r.map((c, j) => ({ text: c, options: { bold: i === 0, color: i === 0 ? MUTED : INK, fontSize: i === 0 ? 13 : 16, align: j ? "right" : "left",
      border: [{ type: "none" }, { type: "none" }, { pt: i === 0 ? 1 : 0.5, color: LINE }, { type: "none" }] } }))),
      { x: 6.85, y: 2.6, w: 5.5, colW: [3.5, 2.0], rowH: 0.62 });
  }

  // 9 ─ debugging
  {
    const s = add(); title(s, "Debugging", "Tools to see inside the system, and the bugs they found");
    const tools = [["FaStream", "Structured JSON logs", "tagged with job, sweep and worker IDs"], ["FaEye", "RabbitMQ console", "queue depth, unacked and dead-lettered messages"],
      ["FaTerminal", "redis-cli · psql · bskcloud-admin dlq", "and an attempts endpoint per sweep"], ["FaBomb", "Fault-injection + timing scripts", "used as debugging tools"]];
    const bugs = [["Fork after threads", "a child hung on its first Parquet write → fork server"], ["Output writing dominated", "not Basilisk → preload modules, warm caches"],
      ["Killed workers' attempts", "stayed 'running' → closed as lost on redelivery"], ["Broker restart", "workers crash, then restart → found by fault injection"]];
    txt(s, "Tools", { x: 0.6, y: 1.75, w: 5, h: 0.45, fontSize: 20, bold: true, color: NAVY });
    for (let i = 0; i < 4; i++) { await badge(s, 0.6, 2.35 + i * 1.08, 0.65, tools[i][0], TEAL);
      txt(s, [{ text: tools[i][1], options: { bold: true, color: NAVY, breakLine: true } }, { text: tools[i][2], options: { fontSize: 14, color: MUTED } }], { x: 1.45, y: 2.32 + i * 1.08, w: 4.6, h: 0.8, fontSize: 16 }); }
    txt(s, "Bugs found", { x: 6.7, y: 1.75, w: 5, h: 0.45, fontSize: 20, bold: true, color: NAVY });
    for (let i = 0; i < 4; i++) { const y = 2.3 + i * 1.08; card(s, 6.7, y, 6.0, 0.92);
      await badge(s, 6.88, y + 0.17, 0.58, "FaBug", ORANGE);
      txt(s, [{ text: bugs[i][0], options: { bold: true, color: NAVY, breakLine: true } }, { text: bugs[i][1], options: { fontSize: 14, color: INK } }], { x: 7.65, y: y + 0.1, w: 4.9, h: 0.75, fontSize: 16, valign: "middle" }); }
  }

  // 10 ─ demo
  {
    const s = add("DARK");
    txt(s, "Live demo", { x: 0.8, y: 0.9, w: 11, h: 1.0, fontSize: 48, bold: true, color: "FFFFFF" });
    txt(s, "Docker Compose · 4 workers", { x: 0.8, y: 1.85, w: 11, h: 0.5, fontSize: 22, color: ICE });
    const d = [["FaPlay", "Submit a single run in the web UI"], ["FaSitemap", "Launch a 200-run Monte Carlo sweep"], ["FaStream", "Watch the queue drain"], ["FaBomb", "Kill workers mid-sweep, check the results"]];
    for (let i = 0; i < 4; i++) { const x = 0.8 + i * 3.05;
      s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y: 3.1, w: 2.8, h: 2.9, rectRadius: 0.12, fill: { color: NAVY2 }, line: { color: NAVY2 } });
      await badge(s, x + 0.3, 3.4, 0.9, d[i][0], i % 2 ? TEAL : ORANGE);
      txt(s, String(i + 1), { x: x + 2.0, y: 3.35, w: 0.6, h: 0.6, fontSize: 28, bold: true, color: ICE, align: "right" });
      txt(s, d[i][1], { x: x + 0.3, y: 4.55, w: 2.3, h: 1.3, fontSize: 18, color: "FFFFFF" }); }
  }

  // 11 ─ scaling (native chart)
  {
    const s = add(); title(s, "Workload: scaling a 200-run sweep", "Near-linear up to the machine's 4 cores");
    card(s, 0.6, 1.75, 7.6, 4.95);
    s.addChart(pres.charts.LINE, [{ name: "Makespan (s)", labels: ["1", "2", "4", "8"], values: [208.5, 103.0, 55.3, 59.1] }], {
      x: 0.8, y: 1.9, w: 7.2, h: 4.7, chartColors: [ORANGE], lineSize: 3, lineDataSymbol: "circle", lineDataSymbolSize: 9,
      showTitle: true, title: "Time to finish 200 runs (seconds)", titleFontSize: 14, titleColor: NAVY, titleFontFace: "Calibri",
      showValue: true, dataLabelPosition: "t", dataLabelFontSize: 12, dataLabelColor: INK, dataLabelFormatCode: "0",
      showCatAxisTitle: true, catAxisTitle: "workers", catAxisTitleFontSize: 12, catAxisTitleColor: MUTED,
      catAxisLabelColor: MUTED, valAxisLabelColor: MUTED, catAxisLabelFontSize: 12, valAxisLabelFontSize: 12,
      valAxisMinVal: 0, valAxisMaxVal: 240, valGridLine: { color: "E2E6EE", size: 0.75 }, catGridLine: { style: "none" }, showLegend: false });
    const st = [["3.77×", "faster with 4 workers than 1"], ["55 s", "for 200 runs with 4 workers"], ["137 s", "same runs in one plain Python loop"]];
    for (let i = 0; i < 3; i++) { const y = 1.75 + i * 1.7; card(s, 8.55, y, 4.15, 1.5);
      txt(s, st[i][0], { x: 8.85, y: y + 0.15, w: 3.6, h: 0.75, fontSize: 40, bold: true, color: i ? NAVY : ORANGE });
      txt(s, st[i][1], { x: 8.85, y: y + 0.9, w: 3.7, h: 0.45, fontSize: 14, color: MUTED }); }
  }

  // 12 ─ fault tolerance (native scatter)
  {
    const s = add(); title(s, "Fault tolerance", "80 runs on 4 workers while injecting 6 faults");
    card(s, 0.6, 1.75, 7.6, 4.95);
    s.addChart(pres.charts.SCATTER, [{ name: "t", values: TL.map(p => p[0]) }, { name: "Runs done", values: TL.map(p => p[1]) }], {
      x: 0.8, y: 1.9, w: 7.2, h: 4.2, chartColors: [TEAL], lineSize: 3, lineDataSymbol: "none",
      showTitle: true, title: "Completed runs over time", titleFontSize: 14, titleColor: NAVY, titleFontFace: "Calibri",
      showValAxisTitle: true, valAxisTitle: "runs done", valAxisTitleFontSize: 12, valAxisTitleColor: MUTED,
      showCatAxisTitle: true, catAxisTitle: "seconds since submission", catAxisTitleFontSize: 12, catAxisTitleColor: MUTED,
      catAxisLabelColor: MUTED, valAxisLabelColor: MUTED, catAxisLabelFontSize: 12, valAxisLabelFontSize: 12,
      valAxisMinVal: 0, valAxisMaxVal: 80, catAxisMinVal: 0, catAxisMaxVal: 90,
      valGridLine: { color: "E2E6EE", size: 0.75 }, catGridLine: { style: "none" }, showLegend: false });
    txt(s, "Faults at 9 s worker kill · 17 s broker restart · 26 s Redis flush · 35 s worker kill · 43 s broker restart · 51 s Redis flush",
      { x: 0.9, y: 6.1, w: 7.1, h: 0.5, fontSize: 12, color: MUTED });
    const st = [["80 / 80", "jobs with exactly one result"], ["8", "redeliveries handled, 6 recognized as already done"], ["4 / 4", "checks pass, also with 5 worker kills on 60 runs"]];
    for (let i = 0; i < 3; i++) { const y = 1.75 + i * 1.7; card(s, 8.55, y, 4.15, 1.5);
      txt(s, st[i][0], { x: 8.85, y: y + 0.15, w: 3.6, h: 0.75, fontSize: 40, bold: true, color: i ? NAVY : TEAL });
      txt(s, st[i][1], { x: 8.85, y: y + 0.9, w: 3.7, h: 0.5, fontSize: 14, color: MUTED }); }
  }

  // 13 ─ bottlenecks
  {
    const s = add(); title(s, "What it handles, and the bottlenecks", "Measured on one 4-vCPU virtual machine");
    const st = [["3.6", "runs per second with 4 workers"], ["55 s", "for a 200-run Monte Carlo sweep"], ["4–5 ms", "median status poll, 50 users during a sweep"]];
    for (let i = 0; i < 3; i++) { const x = 0.6 + i * 4.1; card(s, x, 1.75, 3.9, 1.6);
      txt(s, st[i][0], { x: x + 0.3, y: 1.85, w: 3.3, h: 0.8, fontSize: 40, bold: true, color: ORANGE });
      txt(s, st[i][1], { x: x + 0.3, y: 2.65, w: 3.4, h: 0.55, fontSize: 14, color: MUTED }); }
    const b = [["CPU cores", "Throughput stops at one worker per core"], ["Per-run overhead", "~0.35 s on a 0.7 s simulation; writing outputs costs more than Basilisk"],
      ["Shared host", "API and stores took 10 % of sweep throughput under polling load"], ["Queue wait", "~27 s median for a 200-run sweep; single runs jump ahead by priority"]];
    for (let i = 0; i < 4; i++) { const x = 0.6 + (i % 2) * 6.25, y = 3.65 + Math.floor(i / 2) * 1.35; card(s, x, y, 5.95, 1.15);
      txt(s, String(i + 1), { x: x + 0.25, y: y + 0.15, w: 0.6, h: 0.85, fontSize: 34, bold: true, color: TEAL, valign: "middle" });
      txt(s, [{ text: b[i][0], options: { bold: true, color: NAVY, breakLine: true } }, { text: b[i][1], options: { fontSize: 14, color: INK } }], { x: x + 0.95, y: y + 0.12, w: 4.8, h: 0.95, fontSize: 17, valign: "middle" }); }
    txt(s, "Next limits at larger scale (not stress-tested): the single RabbitMQ, Redis and PostgreSQL instances.", { x: 0.6, y: 6.45, w: 12, h: 0.4, fontSize: 12, italic: true, color: MUTED });
  }

  // 14 ─ takeaways
  {
    const s = add("DARK");
    txt(s, "Takeaways", { x: 0.8, y: 0.7, w: 11, h: 0.9, fontSize: 44, bold: true, color: "FFFFFF" });
    const t = [["FaCheckDouble", "With at-least-once delivery, exactly-once results are the application's job"], ["FaDatabase", "Each store holds the state it suits: durable, fast, big files, pending work"],
      ["FaClock", "Per-job overhead decides the economics of short jobs"], ["FaBomb", "Fault injection finds bugs that unit tests don't"]];
    for (let i = 0; i < 4; i++) { await badge(s, 0.8, 1.95 + i * 1.05, 0.75, t[i][0], i % 2 ? TEAL : ORANGE);
      txt(s, t[i][1], { x: 1.85, y: 1.95 + i * 1.05, w: 10.5, h: 0.75, fontSize: 22, color: "FFFFFF", valign: "middle" }); }
    txt(s, [{ text: "github.com/Accommodus/BSK-Cloud", options: { bold: true, color: ORANGE } }, { text: "     Thank you!", options: { color: "FFFFFF" } }],
      { x: 0.8, y: 6.3, w: 11.5, h: 0.6, fontSize: 22 });
  }

  await pres.writeFile({ fileName: OUT });
  await applyTheme(OUT, THEME);
  console.log("wrote", OUT, n, "slides");
})();
