export const commands = {
  ask: "跨会话对话",
  spawn: "新建并行 Agent",
  handoff: "交接会话",
  worktree: "查看工作区变更",
  terminal: "打开终端",
  files: "浏览文件",
  schedule: "定时唤醒",
};
export const models = {
  claude: ["claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-4-5", "claude-sonnet-4-5"],
  codex: ["gpt-6.2-astra", "gpt-6.1-sol"],
  agy: [
    "gemini-4-neon-high",
    "claude-opus-5-5-high",
    "claude-sonnet-5-5-high",
    "gemini-3.8-flash-high",
    "gemini-4-hydrogen-high",
  ],
  dsh: [],
  mock: ["mock"],
};
export const providerMeta = {
  claude: { label: "Claude Code", hint: "Anthropic CLI · 深度代码与长上下文" },
  codex: { label: "Codex", hint: "OpenAI CLI · 工程实现与自动化" },
  agy: { label: "Antigravity", hint: "Google AGY CLI · Gemini / Claude 多模型" },
  dsh: { label: "DSH", hint: "Headless Shell Agent" },
  mock: { label: "Mock", hint: "本地演示与审批测试" },
};
export function providerNames(providers) {
  return [
    ...providers
      .filter((p) => p.available && p.name !== "mock")
      .map((p) => p.name),
    "mock",
  ];
}
export function workspaceFor(session, spaces, localHosts) {
  const normalize = (p) => {
    const path = (p || "").replaceAll("\\", "/").replace(/\/+$/, "");
    return /^[A-Za-z]:/.test(path) ? path.toLowerCase() : path;
  };
  const path = normalize(session.cwd);
  const host = (id) => (!id || localHosts.includes(id) ? "" : id);
  return (
    spaces
      .filter((w) => host(w.host_id) === host(session.host_id))
      .filter(
        (w) =>
          path === normalize(w.path) ||
          path.startsWith(normalize(w.path) + "/"),
      )
      .sort((a, b) => b.path.length - a.path.length)[0]?.id || ""
  );
}
