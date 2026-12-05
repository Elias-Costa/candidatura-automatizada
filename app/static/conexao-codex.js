const codexStatus = document.getElementById("codex-status");
const codexConnect = document.getElementById("connect-codex");
const codexContinue = document.getElementById("open-codex-login");
const codexInstall = document.getElementById("install-codex");
const codexMessages = {
  unavailable: "Instale o Codex CLI e reinicie a aplicação para conectar sua conta.",
  disconnected: "Conecte sua conta do ChatGPT para usar o Codex.",
  starting: "Preparando o login do ChatGPT…",
  awaiting_browser: "Conclua o login na página oficial do ChatGPT.",
  connected: "Conta conectada.",
  error: "Não foi possível conectar a conta. Tente novamente.",
};
let codexLoginTab = null;

function showCodexState({ status, auth_url: authUrl }) {
  const active = document.activeElement;
  const message = codexMessages[status];
  if (codexStatus.textContent !== message) codexStatus.textContent = message;
  codexConnect.hidden = status !== "disconnected" && status !== "error";
  codexContinue.hidden = status !== "awaiting_browser";
  codexInstall.hidden = status !== "unavailable";
  if (authUrl) {
    codexContinue.href = authUrl;
  } else {
    codexContinue.removeAttribute("href");
  }
  const replacedControl = (active === codexConnect || active === codexContinue) && active.hidden;
  const loginLinkReady = active === codexStatus && !codexContinue.hidden;
  if (replacedControl || loginLinkReady) {
    (codexContinue.hidden ? codexStatus : codexContinue).focus();
  }
}

async function checkCodexConnection(start = false) {
  let state;
  try {
    const response = await fetch(
      start ? "/api/codex/conectar" : "/api/codex",
      start ? { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" } : {}
    );
    if (!response.ok) throw new Error();
    state = await response.json();
  } catch {
    state = { status: "error" };
  }
  showCodexState(state);

  if (state.status === "awaiting_browser" && codexLoginTab) {
    // O link visível continua disponível quando o navegador bloqueia a nova aba.
    if (!codexLoginTab.closed) codexLoginTab.location.replace(state.auth_url);
    codexLoginTab = null;
  }
  if (state.status === "starting" || state.status === "awaiting_browser") {
    window.setTimeout(checkCodexConnection, 1500);
  } else if (codexLoginTab) {
    codexLoginTab.close();
    codexLoginTab = null;
  }
}

codexConnect.addEventListener("click", () => {
  if (codexConnect.hidden) return;
  codexLoginTab = window.open("about:blank", "_blank");
  if (codexLoginTab) codexLoginTab.opener = null;
  showCodexState({ status: "starting" });
  checkCodexConnection(true);
});

checkCodexConnection();
