const zh = {
  intro:"在这台电脑上运行 Bot 竞技。",language:"界面语言",hardware:"硬件与任务限制",parallel:"总任务并发",builds:"构建并发",
  matches:"比赛并发",bots:"同场并发 Bot 上限",recommended:"使用推荐配置",save:"保存设置",providers:"模型供应商",
  providerHelp:"可选。需要 AI 生成 Bot 时配置供应商。API Key 由 Windows 按账户保护。",
  connection:"连接标识",protocol:"接口协议",endpoint:"API 基础地址",key:"API Key",saveProvider:"保存供应商",
  compete:"创建或导入比赛",competitiveHelp:"启动运行环境后，进入竞技工作台登记模型或提交本地 Bot，再使用赛事向导。",
  install:"安装或更新 WSL",start:"启动运行环境",enter:"打开竞技工作台",rankings:"查看排名与回放",
  backup:"下载数据库备份",chooseBackup:"选择可信的备份",restore:"恢复备份",exit:"关闭桌面版",
  starting:"正在初始化 PostgreSQL 和沙箱。首次导入可能需要几分钟。",ready:"运行环境已通过隔离检查，可以创建比赛。",
  stopped:"请选择语言、配置或跳过供应商，然后启动运行环境。","wsl-required":"Windows 需要 WSL 2。安装后可能需要重启电脑。",
  "distro-conflict":"已存在同名 WSL 环境，系统无法确认它是本程序创建的。",
  "payload-invalid":"安装包中的 Linux 运行组件缺失或校验失败。请重新安装。",
  "import-failed":"无法导入 WSL 2 环境。请核对虚拟化、WSL 版本和可用磁盘。",
  "guest-failed":"本地服务或沙箱自检失败。请查看本地数据目录中的 runtime.log。",
  restoring:"正在将备份恢复到独立数据库。","restore-complete":"还原成功，原数据库保留在 WSL 环境中。请启动运行环境。",
  "restore-failed":"还原失败。请确认备份来自兼容的 AI Arena PostgreSQL 17 实例。",
  restart:"重启运行环境",edit:"编辑",remove:"移除",saved:"设置已保存。运行中修改供应商后，重启环境生效。",
  installOpened:"已请求 Windows 安装 WSL。安装完成后如有提示，请重启电脑。",
  confirmRestore:"确认从可信备份恢复？这会关闭当前服务并用备份切换工作数据库。",
  confirmRestart:"是否重启运行环境？正在开发或执行的任务可能中断，并按租约恢复。",
  choose:"请先选择备份文件。",fail:"操作失败",cpu:"逻辑处理器",memory:"内存"
};
const en = {
  starting:"Starting PostgreSQL and validating the sandbox. First import can take a few minutes.",
  ready:"The local runtime passed its isolation checks. You can create a competition.",
  stopped:"Choose a language, configure a provider if needed, then start the runtime.",
  "wsl-required":"Windows needs WSL 2. Installation may require a restart.",
  "distro-conflict":"A WSL distribution with this name exists and could not be verified as managed by this app.",
  "payload-invalid":"The bundled runtime is missing or failed the checksum. Reinstall the app.",
  "import-failed":"WSL 2 could not import the runtime. Check virtualization, WSL updates, and free disk space.",
  "guest-failed":"A local service or sandbox check failed. See runtime.log in the application data folder.",
  restoring:"Restoring the backup into a separate database.",
  "restore-complete":"Restore completed. The prior database was retained. Start the runtime to use the restored database.",
  "restore-failed":"Restore failed. Confirm the file is a backup from a compatible Arena PostgreSQL 17 instance.",
  restart:"Restart runtime",edit:"Edit",remove:"Remove",saved:"Settings saved. Restart a running runtime to apply provider changes.",
  installOpened:"Windows was asked to install WSL. Restart the computer if prompted.",
  confirmRestore:"Restore from this trusted backup? This stops the runtime and switches the working database.",
  confirmRestart:"Restart the runtime? Current generation and match jobs can be interrupted and recovered by the scheduler.",
  choose:"Choose a backup file first.",fail:"Operation failed",cpu:"logical processors",memory:"memory"
};
const by = id => document.getElementById(id);
const fields = ["parallel","builds","matches","bots"];
const originals = new Map([...document.querySelectorAll("[data-i]")].map(x => [x.dataset.i,x.textContent]));
let state;
let language = "en";
let loading = false;
let showing;
const phrase = key => (language === "zh" ? zh[key] : en[key]) || originals.get(key) || key;

function translate() {
  document.documentElement.lang = language === "zh" ? "zh-CN" : "en";
  for (const x of document.querySelectorAll("[data-i]")) x.textContent = phrase(x.dataset.i);
  if (state) render(state);
}

function notice(value) {
  by("notice").textContent = value;
  by("notice").hidden = !value;
}

async function request(path, opts={}) {
  const response = await fetch(path, {cache:"no-store", ...opts});
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail || phrase("fail"));
  }
  return response;
}

function render(data) {
  const busy = loading || ["starting","restoring"].includes(data.stage);
  const ready = data.stage === "ready";
  by("status").textContent = phrase(data.stage);
  by("hardware").textContent = data.hardware.cpus+" "+phrase("cpu")+" · "+data.hardware.memoryGiB+" GiB "+phrase("memory");
  by("install").hidden = !["wsl-required","import-failed"].includes(data.stage);
  by("install").disabled = busy;
  by("start").textContent = phrase(ready ? "restart" : "start");
  for (const key of ["start","save","recommended"]) by(key).disabled = busy;
  for (const key of ["enter","backup","restore"]) by(key).disabled = !ready || busy;
  by("rankings").hidden = !ready;
  const signature = JSON.stringify([language,busy,data.providers]);
  if (signature === showing) return;
  showing = signature;
  const rows = data.providers.slice().sort((a,b) => a.service.localeCompare(b.service)).map(provider => {
    const row = document.createElement("li");
    row.textContent = provider.service+" · "+provider.kind+" · "+provider.url;
    const edit = document.createElement("button"), remove = document.createElement("button");
    edit.textContent = phrase("edit");
    remove.textContent = phrase("remove");
    edit.disabled = remove.disabled = busy;
    edit.onclick = () => {
      for (const key of ["service","kind","url"]) by(key).value = provider[key];
      by("key").value = "";
      by("key").focus();
    };
    remove.onclick = () => settings({service:provider.service,remove:true});
    row.append(edit,remove);
    return row;
  });
  by("providers").replaceChildren(...rows);
}

async function status() {
  const result = await (await request("/desktop/api/status")).json();
  if (!state) {
    language = result.language;
    by("language").value = language;
    for (const key of fields) by(key).value = result.limits[key];
    translate();
  }
  state = result;
  render(state);
}

async function action(fn) {
  if (loading) return;
  loading = true;
  if (state) render(state);
  notice("");
  try { await fn(); }
  catch (error) { notice(error.message); }
  finally {
    loading = false;
    await status().catch(() => {});
  }
}

const payload = () => ({language, limits:Object.fromEntries(fields.map(key => [key,Number(by(key).value)]))});
const post = (url,value) => request(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(value??{})});
const settings = value => action(async () => {
  await post("/desktop/api/settings",{...payload(),...value});
  by("key").value = "";
  notice(phrase("saved"));
});

by("language").onchange = () => {language=by("language").value;translate();};
by("recommended").onclick = () => {for (const key of fields) by(key).value = state.recommended[key];};
by("save").onclick = () => settings({});
by("provider").onsubmit = event => {
  event.preventDefault();
  void settings({service:by("service").value,provider:{kind:by("kind").value,url:by("url").value,key:by("key").value}});
};
by("install").onclick = () => action(async () => {await post("/desktop/api/install-runtime");notice(phrase("installOpened"));});
by("start").onclick = () => action(async () => {
  if (state.stage==="ready" && !window.confirm(phrase("confirmRestart"))) return;
  await post("/desktop/api/settings",payload());
  await post("/desktop/api/start");
});
by("enter").onclick = () => {
  const form = document.createElement("form");
  form.method = "post";
  form.action = "/desktop/enter";
  document.body.appendChild(form);
  form.submit();
};
by("backup").onclick = () => action(async () => {
  const file = await (await post("/__desktop/backup")).blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(file);
  a.download = "ai-arena-desktop.dump";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href),2000);
});
by("restore").onclick = () => action(async () => {
  const file = by("backup-file").files[0];
  if (!file) throw new Error(phrase("choose"));
  if (window.confirm(phrase("confirmRestore"))) {
    await request("/desktop/api/restore",{method:"POST",body:file});
    by("backup-file").value = "";
  }
});
by("exit").onclick = () => {void post("/desktop/api/exit").catch(() => {});};
void status().catch(error => notice(error.message));
setInterval(() => {void status().catch(() => {});},1800);
