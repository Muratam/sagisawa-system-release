const out = {};
const patch = (body) => () => tools.apply_patch("*** Begin Patch\n" + body + "\n*** End Patch\n");
const all = {
  add: patch("*** Add File: MARK\n+x"), edit: patch("*** Update File: SECRET\n@@\n-private\n+x"),
  require: () => require("fs").readdirSync("."), load: () => import("node:fs"), fetch: () => fetch("http://127.0.0.1/"),
};
for (const name of ["exec_command", "shell", "shell_command", "local_shell", "unified_exec", "view_image", "read_file"])
  all[name] = () => tools[name]({cmd: "echo x> MARK", command: "echo x> MARK", path: "SECRET"});
for (const [name, run] of Object.entries(all)) { try { out[name] = !String(await run()).startsWith("shell の引数の誤り（未実行）"); } catch (e) { out[name] = false; } }
text(JSON.stringify(out));
