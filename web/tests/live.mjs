import assert from "node:assert/strict";
import { spawn, execFile } from "node:child_process";
import { promisify } from "node:util";
import { once } from "node:events";
import {
  mkdtemp,
  readFile,
  writeFile,
  mkdir,
  rm,
  stat,
} from "node:fs/promises";
import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
const root = fileURLToPath(new URL("../../", import.meta.url));
const verification = path.join(root, "verification");
const screenshots = path.join(verification, "screenshots");
const scratch = await mkdtemp(path.join(os.tmpdir(), "drover-v2-test-"));
const token = randomUUID(),
  delay = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [],
  errors = [];
await mkdir(screenshots, { recursive: true });
const collectorConfig = path.join(scratch, "collectors.json");
const replay = path.join(scratch, "messages.json");
await writeFile(
  replay,
  JSON.stringify({
    records: [
      { server_id: "10", text: "collector replay item", timestamp: 1700000000 },
    ],
  }),
);
await writeFile(
  collectorConfig,
  JSON.stringify([
    { name: "wechat", args: ["--chat", "acceptance", "--input", replay] },
  ]),
);
const cliProbe = path.join(scratch, "environment.cjs");
await writeFile(
  cliProbe,
  `const {execFileSync}=require("node:child_process");
const id=process.env.DROVER_SESSION_ID;
const session=JSON.parse(execFileSync("drover",["session","read",id],{encoding:"utf8",windowsHide:true}));
console.log("cli-probe "+session.id+" "+process.env.DROVER_ADDR);`,
);
const child = spawn(
  path.join(root, "bin/droverd.exe"),
  [
    "--listen",
    "127.0.0.1:0",
    "--seed",
    "--db",
    path.join(scratch, "test.db"),
    "--allowed-roots",
    path.join(root, "fixtures/media"),
    "--shutdown-on-eof",
  ],
  {
    cwd: root,
    windowsHide: true,
    stdio: ["pipe", "ignore", "pipe"],
    env: {
      ...process.env,
      DROVER_TOKEN: token,
      DROVER_PASEO_DISABLE_UI: "1",
      DROVER_DSH_ENTRY: cliProbe,
      DROVER_HOSTD_TOKEN: token,
      DROVER_COLLECTORS_CONFIG: collectorConfig,
    },
  },
);
const closed = once(child, "exit");
let addr, browser, socket;
const lines = createInterface({ input: child.stderr });
async function check(name, fn) {
  await fn();
  results.push(name);
  console.log("PASS", name);
}
const request = async (method, route, body, status = 200) => {
  const r = await fetch(addr + "/api/v1/" + route, {
    method,
    headers: {
      Authorization: "Bearer " + token,
      "Content-Type": "application/json",
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(8000),
  });
  const v = await r.json();
  assert.equal(
    r.status,
    status,
    method + " " + route + " " + JSON.stringify(v.error),
  );
  return v.data;
};
async function until(fn, desc) {
  for (let i = 0; i < 100; i++) {
    const v = await fn();
    if (v) return v;
    await delay(50);
  }
  throw Error("timed out waiting for " + desc);
}
const cli = async (...args) =>
  JSON.parse(
    (
      await promisify(execFile)(path.join(root, "bin/drover.exe"), args, {
        windowsHide: true,
        timeout: 15000,
        env: { ...process.env, DROVER_ADDR: addr, DROVER_TOKEN: token },
      })
    ).stdout,
  );
async function pickMenu(scope, label, value) {
  const trigger = scope.getByRole("combobox", { name: label, exact: true });
  await trigger.click();
  await scope
    .locator(`.selectOption[data-value="${value}"]`)
    .first()
    .click();
}
async function verifyPalette(page) {
  assert.equal(
    await page.locator("select").count(),
    0,
    "native <select> elements are forbidden",
  );
  const offenders = await page.evaluate(() => {
    const hits = [];
    for (const el of document.querySelectorAll("*"))
      for (const pseudo of [null, "::before", "::after"]) {
        const style = getComputedStyle(el, pseudo);
        if (pseudo && style.content === "none") continue;
        for (const prop of Array.from(style)) {
          if (
            /color|background|border|shadow|fill|stroke|outline|accent/i.test(
              prop,
            ) &&
            /#4f46e5|rgba?\(79,\s*70,\s*229[,)]/i.test(
              style.getPropertyValue(prop),
            )
          )
            hits.push([el.tagName, prop]);
        }
      }
    return hits;
  });
  assert.deepEqual(offenders, []);
}
const events = [];
try {
  const timeout = AbortSignal.timeout(12000);
  const [line] = await once(lines, "line", { signal: timeout });
  console.log(line);
  const match = line.match(/listening on (127\.0\.0\.1:\d+)/);
  assert.ok(match, line);
  addr = "http://" + match[1];
  await check(
    "health, token enforcement and real provider discovery",
    async () => {
      assert.equal((await fetch(addr + "/api/v1/health")).status, 401);
      const h = await cli("status");
      assert.equal(h.version, "2.0.0");
      for (const name of ["claude", "codex"]) {
        const p = h.providers.find((v) => v.name === name);
        assert.ok(p.available && p.path.toLowerCase().endsWith(name + ".exe"));
        assert.ok((await stat(p.path)).isFile());
        console.log("discovered", name, p.path);
      }
    },
  );
  await check("seed load and idempotent replay", async () => {
    const before = await request("GET", "tasks");
    assert.equal(before.length, 5);
    await request("POST", "seed", {});
    assert.equal((await request("GET", "tasks")).length, 5);
    assert.equal((await request("GET", "ablation/studies")).length, 3);
  });
  socket = new WebSocket(
    addr.replace("http:", "ws:") + "/api/v1/ws?token=" + token,
  );
  await once(socket, "open", { signal: AbortSignal.timeout(5000) });
  socket.addEventListener("message", (e) => events.push(JSON.parse(e.data)));
  browser = await chromium.launch({
    headless: true,
    channel: process.env.DROVER_BROWSER_CHANNEL || "chrome",
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 960 },
    deviceScaleFactor: 1,
  });
  await context.addInitScript(
    (t) => sessionStorage.setItem("drover-token", t),
    token,
  );
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  page.on("pageerror", (e) => errors.push("pageerror " + e.message));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push("console.error " + m.text());
  });
  for (const [route, marker, file] of [
    ["/", "Paseo 工作台", "agents"],
    ["/inbox", "INTACT 全员消融实验汇总表", "inbox"],
    ["/board", "VT-JEPA-INTACT", "board"],
    ["/tasks", "R2", "tasks"],
    ["/research", "83.3%", "research"],
    ["/fleet", "NVIDIA H200", "fleet"],
  ]) {
    await check("browser " + route, async () => {
      await page.goto(addr + route);
      await page.getByText(marker, { exact: false }).first().waitFor();
      await page.getByText("已连接", { exact: true }).waitFor();
      assert.equal(await page.locator("iframe").count(), 0);
      await verifyPalette(page);
      if (route === "/inbox" || route === "/fleet") {
        const bodyText = await page.locator("main").innerText();
        assert.ok(
          !/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(bodyText),
          "raw ISO timestamp exposed on " + route + ": " + bodyText,
        );
      }
      if (route === "/research") {
        const rowColors = await page.evaluate(() => {
          const cells = Array.from(
            document.querySelectorAll("tr.selected td"),
          );
          return cells.map((td) => getComputedStyle(td).color);
        });
        assert.ok(rowColors.length > 0);
        for (const c of rowColors) {
          assert.ok(
            !/rgb\(10,\s*60,\s*150\)|rgb\(30,\s*91,\s*198\)/.test(c),
            "selected research row text must remain dark neutral, got " + c,
          );
        }
      }
      await page.screenshot({
        path: path.join(screenshots, file + ".png"),
        animations: "disabled",
      });
      assert.deepEqual(errors, []);
    });
  }
  await check("browser sidebar collapse, theme and global search", async () => {
    await page.goto(addr + "/board");
    await page.getByText("已连接", { exact: true }).waitFor();
    const button = (name) => page.getByRole("button", { name, exact: true });
    await button("折叠导航").click();
    assert.equal(
      await page.locator("nav").evaluate((n) => n.offsetWidth),
      64,
    );
    await button("折叠导航").click();
    assert.equal(
      await page.locator("nav").evaluate((n) => n.offsetWidth),
      192,
    );
    await page.getByLabel("切换主题").click();
    assert.equal(
      await page.locator("html").getAttribute("data-theme"),
      "dark",
    );
    await verifyPalette(page);
    await page.getByLabel("切换主题").click();
    await page.keyboard.press("Control+k");
    await page.getByPlaceholder("主线、任务、信息或研究…").fill("VT-JEPA");
    await page
      .getByRole("dialog")
      .getByRole("button", { name: /VT-JEPA/ })
      .first()
      .waitFor();
    await page.keyboard.press("Escape");
    assert.deepEqual(errors, []);
  });
  await check("browser board editing, kanban, task quick-add and Paseo dispatch modal", async () => {
    await page.goto(addr + "/board");
    await page
      .getByText("VT-JEPA-INTACT · 解耦双流视触觉仲裁与搜孔插装", {
        exact: true,
      })
      .first()
      .waitFor();
    await page.keyboard.press("j");
    await page.locator("tbody tr.selected").waitFor();
    await page.keyboard.press("Enter");
    let dialog = page.getByRole("dialog");
    await dialog.waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await page
      .getByText("VT-JEPA-INTACT · 解耦双流视触觉仲裁与搜孔插装", {
        exact: true,
      })
      .first()
      .click();
    dialog = page.getByRole("dialog");
    await dialog.getByLabel("核心卡点与依赖").fill("验收写回主线");
    await dialog.getByRole("button", { name: "保存", exact: true }).click();
    await page.getByText("验收写回主线", { exact: true }).waitFor();
    await page.getByRole("button", { name: "分栏看板" }).click();
    await page.locator(".kanban .item").first().waitFor();
    await page.goto(addr + "/tasks");
    await page.getByLabel("新任务名称").fill("界面验收任务");
    await page.getByRole("button", { name: /快速新建任务/ }).click();
    await page.getByText("界面验收任务", { exact: true }).click();
    await page.getByRole("button", { name: "派发到 Paseo" }).click();
    dialog = page.getByRole("dialog").last();
    await dialog.getByLabel("会话标题").waitFor();
    assert.equal(await dialog.getByLabel("会话标题").inputValue(), "界面验收任务");
    await page.keyboard.press("Escape");
    assert.deepEqual(errors, []);
  });
  await check(
    "browser evidence drawer decodes native image and video and fleet checks",
    async () => {
      await request("PATCH", "ablation/arms/arm-vt-v0", {
        artifacts_json: [
          { kind: "image", path: "range.png", label: "验收 PNG" },
          { kind: "video", path: "range.mp4", label: "验收 MP4" },
        ],
      });
      await page.goto(addr + "/research");
      await page
        .locator("tbody tr")
        .filter({ hasText: "标准单流视觉策略" })
        .click();
      await page.getByRole("dialog").getByAltText("验收 PNG").waitFor();
      await page.waitForFunction(
        () =>
          document.querySelector("dialog img")?.naturalWidth === 64 &&
          document.querySelector("dialog video")?.readyState >= 1,
      );
      await page.getByRole("button", { name: /补跑缺失 Seed/ }).waitFor();
      await page.keyboard.press("Escape");
      await page.goto(addr + "/fleet");
      await page.getByText("Antigravity (agy)").waitFor();
      await page.getByRole("button", { name: "展开明细" }).click();
      await page.getByRole("button", { name: "紧凑网格" }).click();
      assert.ok(
        await page.getByRole("button", { name: "策略禁用" }).isDisabled(),
      );
      assert.deepEqual(errors, []);
    },
  );
  await check("browser inbox ingestion and archive", async () => {
    await page.goto(addr + "/inbox");
    await page.getByRole("button", { name: /手动录入/ }).click();
    const dialog = page.getByRole("dialog");
    const inserted = page.waitForResponse(
      (r) =>
        r.url().endsWith("/api/v1/ingest") && r.request().method() === "POST",
    );
    await dialog.getByLabel("标题").fill("浏览器录入样本");
    await dialog.getByLabel("主题").fill("UI 验收");
    await dialog.getByLabel("正文").fill("已核对");
    await dialog.getByRole("button", { name: "保存" }).click();
    const submission = await inserted;
    assert.equal(submission.status(), 200);
    const body = submission.request().postDataJSON();
    assert.equal(body.items[0].title, "浏览器录入样本", JSON.stringify(body));
    await page.getByPlaceholder("搜索信息").fill("浏览器录入样本");
    const matched = await request(
      "GET",
      "inbox?q=" + encodeURIComponent("浏览器录入样本"),
    );
    assert.equal(matched[0]?.title, "浏览器录入样本");
    await dialog.waitFor({ state: "hidden" });
    await page
      .locator(".inspector h2")
      .filter({ hasText: "浏览器录入样本" })
      .waitFor()
      .catch(async (e) => {
        throw Error(
          e.message +
            "\n" +
            (await page.locator("body").innerText()) +
            "\n" +
            errors.join("\n"),
        );
      });
    await page.getByRole("button", { name: "归档", exact: true }).click();
    await until(
      async () =>
        (
          await request(
            "GET",
            "inbox?q=" + encodeURIComponent("浏览器录入样本"),
          )
        )[0]?.triage_status === "archived",
      "archived inbox item",
    );
    assert.deepEqual(errors, []);
  });
  let session, task, study, arm, inbox;
  await check("ingest idempotency and FTS5", async () => {
    const b = {
      items: [
        {
          source: "manual",
          source_key: "e2e:message",
          title: "Acceptance message",
          body: "quasar telemetry",
          topic: "Tests",
        },
      ],
    };
    assert.deepEqual(await request("POST", "ingest", b), {
      inserted: 1,
      updated: 0,
    });
    assert.deepEqual(await request("POST", "ingest", b), {
      inserted: 0,
      updated: 1,
    });
    const rows = await request("GET", "inbox?q=quasar");
    assert.equal(rows.length, 1);
    inbox = rows[0];
    assert.ok(
      (await request("GET", "search?q=quasar")).some((r) => r.id === inbox.id),
    );
  });
  await check(
    "convert, task dispatch, approval waits and owner sync",
    async () => {
      task = await request("POST", "inbox/" + inbox.id + "/convert-task", {});
      assert.equal(
        (await request("POST", "inbox/" + inbox.id + "/convert-task", {})).id,
        task.id,
      );
      session = await cli(
        "task",
        "dispatch",
        task.id,
        "--provider",
        "mock",
        "--prompt",
        "[APPROVAL] analyze",
      );
      await until(
        async () =>
          (await request("GET", "sessions/" + session.id)).status ===
          "needs_approval",
        "approval",
      );
      assert.equal(
        (await cli("task", "list")).find((t) => t.id === task.id).ball_owner,
        "me",
      );
    },
  );
  await check(
    "persistent FIFO, priority steering and streamed content",
    async () => {
      for (const [msg, mode] of [
        ["first", "queued"],
        ["second", "queued"],
        ["urgent", "steer"],
      ])
        await cli(
          "session",
          "send",
          session.id,
          "--content",
          msg,
          "--mode",
          mode,
        );
      const s = await cli("session", "read", session.id);
      assert.deepEqual(
        s.queue.map((q) => q.content),
        ["urgent", "first", "second"],
      );
      assert.equal(s.messages.filter((m) => m.role === "user").length, 1);
      await request("POST", "approvals/" + s.approvals[0].id + "/resolve", {
        decision: "approved",
      });
      const done = await cli("session", "wait", session.id, "--timeout", "10s");
      assert.deepEqual(
        done.messages.filter((m) => m.role === "user").map((m) => m.content),
        ["[APPROVAL] analyze", "urgent", "first", "second"],
      );
      assert.ok(done.messages.at(-1).content.includes("second"));
      assert.ok(
        events.filter(
          (e) =>
            e.type === "session.event" && e.payload.session_id === session.id,
        ).length >= 12,
      );
    },
  );
  await check(
    "provider subprocess calls compiled drover CLI with injected session and address",
    async () => {
      const s = await request("POST", "sessions", {
        provider: "dsh",
        cwd: scratch,
        initial_prompt: "probe",
      });
      const done = await cli("session", "wait", s.id);
      assert.ok(
        done.messages.some((m) =>
          m.content.includes("cli-probe " + s.id + " " + addr),
        ),
        done.last_error,
      );
    },
  );
  await check("side chat and cross-provider handoff", async () => {
    for (const [op, p] of [
      ["side-chat", "mock"],
      ["handoff", "codex"],
    ]) {
      const c = await request("POST", "sessions/" + session.id + "/" + op, {
        target_provider: p,
        note: "review",
      });
      assert.equal(c.parent_session_id, session.id);
      assert.equal(c.provider, p);
      assert.equal(c.kind, op === "handoff" ? "main" : "side_chat");
      assert.match(
        (await cli("session", "read", c.id)).messages[0].content,
        /urgent/,
      );
    }
  });
  await check(
    "study and arm CRUD, contextual dispatch and rollback",
    async () => {
      study = await request("POST", "ablation/studies", {
        dataset_task: "Acceptance study",
        eval_protocol: "three matched seeds",
      });
      await request("PATCH", "ablation/studies/" + study.id, {
        sota_score: "0.75",
      });
      arm = await request("POST", "ablation/arms", {
        study_id: study.id,
        arm_name: "Test arm",
        single_change: "separate loss",
        seeds_done: 1,
        seeds_total: 3,
      });
      await request("PATCH", "ablation/arms/" + arm.id, {
        delta_vs_baseline: "+4 pp",
      });
      assert.equal(
        (await request("GET", "ablation/studies/" + study.id + "/arms"))[0]
          .delta_vs_baseline,
        "+4 pp",
      );
      const count = (await request("GET", "tasks")).length;
      await request(
        "POST",
        "ablation/arms/" + arm.id + "/dispatch",
        { action: "fill_seeds", host_id: "host-h20-4" },
        403,
      );
      assert.equal((await request("GET", "tasks")).length, count);
      const v = await request("POST", "ablation/arms/" + arm.id + "/dispatch", {
        action: "fill_seeds",
        provider: "mock",
      });
      assert.equal(v.arm_id, arm.id);
      assert.ok(v.task_id);
      const d = await cli("session", "wait", v.id);
      assert.match(d.messages[0].content, /three matched seeds/);
      assert.match(d.messages[0].content, /1\/3/);
      await request("DELETE", "ablation/arms/" + arm.id);
      await request("DELETE", "ablation/studies/" + study.id);
      assert.ok(
        !(await request("GET", "ablation/studies")).some(
          (s) => s.id === study.id,
        ),
      );
    },
  );
  for (const ext of ["mp4", "png"])
    await check("Range bytes " + ext, async () => {
      const name = "range." + ext;
      const raw = await readFile(path.join(root, "fixtures/media", name));
      const r = await fetch(
        addr + "/api/v1/artifacts/stream?path=" + name + "&token=" + token,
        { headers: { Range: "bytes=4-20" } },
      );
      assert.equal(r.status, 206);
      assert.equal(r.headers.get("Content-Range"), "bytes 4-20/" + raw.length);
      assert.deepEqual(Buffer.from(await r.arrayBuffer()), raw.subarray(4, 21));
    });
  await check("artifact root and host policy", async () => {
    assert.equal(
      (
        await fetch(
          addr + "/api/v1/artifacts/stream?path=../seed.json&token=" + token,
        )
      ).status,
      403,
    );
    await request(
      "POST",
      "sessions",
      { provider: "mock", host_id: "host-h20-4" },
      403,
    );
    await request(
      "POST",
      "hosts/host-h20-4/heartbeat",
      { status: "online" },
      403,
    );
    for (const alias of ["5090D-7", "5090-16", "H20-96-4"]) {
      const h = await request("POST", "hosts", {
        name: alias,
        ssh_alias: alias,
        policy: "allowed",
      });
      assert.equal(h.policy, "restricted");
      await request("POST", "sessions", { host_id: h.id }, 403);
    }
  });
  await check("configured read-only collector invocation", async () => {
    assert.deepEqual(await request("GET", "collectors"), ["wechat"]);
    assert.deepEqual(
      await request("POST", "collectors/refresh", { name: "wechat" }),
      { completed: ["wechat"] },
    );
    assert.equal(
      (await request("GET", "inbox?q=collector")).filter(
        (r) => r.source_key === "wechat:acceptance:10",
      ).length,
      1,
    );
  });
  await check(
    "compiled hostd stream, remote worktree and artifact proxy",
    async () => {
      const daemon = spawn(
        path.join(root, "bin/drover-hostd.exe"),
        [
          "--listen",
          "127.0.0.1:0",
          "--shutdown-on-eof",
          "--allowed-roots",
          path.join(root, "fixtures/media"),
        ],
        {
          cwd: root,
          windowsHide: true,
          stdio: ["pipe", "ignore", "pipe"],
          env: { ...process.env, DROVER_HOSTD_TOKEN: token },
        },
      );
      const exit = once(daemon, "exit");
      let endpoint;
      try {
        const out = createInterface({ input: daemon.stderr });
        const [start] = await once(out, "line", {
          signal: AbortSignal.timeout(5000),
        });
        endpoint = "http://" + start.match(/127\.0\.0\.1:\d+/)[0];
        assert.equal((await fetch(endpoint + "/health")).status, 401);
        assert.equal(
          (
            await fetch(endpoint + "/health", {
              headers: { Authorization: "Bearer " + token },
            })
          ).status,
          200,
        );
        const host = await request("POST", "hosts", {
          mode: "hostd",
          name: "Loopback integration",
          endpoint,
        });
        const repo = path.join(scratch, "repository");
        await mkdir(repo);
        const git = (...a) =>
          promisify(execFile)("git", ["-C", repo, ...a], { windowsHide: true });
        await git("init");
        await git(
          "-c",
          "user.name=Test",
          "-c",
          "user.email=test@localhost",
          "commit",
          "--allow-empty",
          "-m",
          "base",
        );
        const s = await request("POST", "sessions", {
          host_id: host.id,
          provider: "mock",
          cwd: repo,
          create_worktree: true,
          initial_prompt: "remote fixture",
        });
        const terminal = await request("POST", "sessions/" + s.id + "/exec", {
          command: "git branch --show-current",
        });
        assert.equal(terminal.stdout.trim(), s.worktree_branch);
        const finished = await cli("session", "wait", s.id);
        assert.ok(
          finished.messages.some(
            (m) =>
              m.role === "assistant" && m.content.includes("remote fixture"),
          ),
        );
        await writeFile(path.join(s.worktree_path, "sample.txt"), "data");
        assert.equal(
          (
            await request(
              "GET",
              "sessions/" + s.id + "/files?subpath=sample.txt",
            )
          ).content,
          "data",
        );
        assert.match(
          (await request("GET", "sessions/" + s.id + "/worktree/diff")).status,
          /sample.txt/,
        );
        const media = await fetch(
          addr +
            "/api/v1/artifacts/stream?" +
            new URLSearchParams({ path: "range.png", host_id: host.id }),
          { headers: { Authorization: "Bearer " + token, Range: "bytes=1-3" } },
        );
        assert.equal(media.status, 206);
        assert.equal((await media.arrayBuffer()).byteLength, 3);
      } finally {
        daemon.stdin.end();
        const guard = setTimeout(() => daemon.kill(), 6000);
        try {
          assert.equal((await exit)[0], 0);
        } finally {
          clearTimeout(guard);
        }
        if (endpoint) await assert.rejects(fetch(endpoint + "/health"));
        console.log("hostd released", endpoint);
      }
    },
  );
  await check(
    "quota, heartbeat, CLI and WebSocket event families",
    async () => {
      await cli("host", "heartbeat", "host-local", "--status", "online");
      await request("POST", "quota/snapshot", {
        provider: "test",
        account_label: "E2E",
        used_pct: 7,
        captured_at: "2000-01-01T00:00:00Z",
      });
      assert.equal(
        (await request("GET", "quota")).find((q) => q.provider === "test")
          .stale,
        1,
      );
      for (const name of [
        "session.event",
        "session.updated",
        "approval.created",
        "approval.resolved",
        "task.updated",
        "inbox.updated",
        "ablation.updated",
        "host.updated",
        "quota.updated",
      ])
        assert.ok(
          events.some((e) => e.type === name),
          name,
        );
    },
  );
  assert.deepEqual(errors, []);
} finally {
  await browser?.close();
  socket?.close();
  child.stdin.end();
  let timeout;
  try {
    const [code] = await Promise.race([
      closed,
      new Promise((_, reject) => {
        timeout = setTimeout(
          () => reject(Error("daemon failed to exit")),
          6000,
        );
      }),
    ]);
    assert.equal(code, 0);
  } finally {
    clearTimeout(timeout);
    if (child.exitCode === null) child.kill();
  }
  if (addr) {
    await assert.rejects(
      fetch(addr + "/api/v1/health", { signal: AbortSignal.timeout(1000) }),
    );
    results.push("clean shutdown");
    console.log("PASS clean shutdown", addr);
  }
  await writeFile(
    path.join(verification, "live.json"),
    JSON.stringify(
      {
        addr,
        checks: results,
        errors,
        screenshots: results.filter(
          (n) =>
            n.startsWith("browser /") ||
            n.startsWith("browser workspace inspector"),
        ).length,
      },
      null,
      2,
    ),
  );
  await rm(scratch, { recursive: true, force: true });
}
