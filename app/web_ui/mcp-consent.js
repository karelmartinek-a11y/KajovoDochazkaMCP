const button = document.getElementById("connect");
const status = document.getElementById("status");
const scope = document.getElementById("requested-scope");
const ticket = new URLSearchParams(location.hash.slice(1)).get("ticket");

const language = document.getElementById("consent-language");
language.value = navigator.languages.some(tag => tag.split("-")[0] === "ml") ? "ml" : "cs";
const labels = {
  title: ["Připojit KájovoDocházku", "KájovoDocházka ബന്ധിപ്പിക്കുക"],
  allow: ["Povolit připojení", "ബന്ധിപ്പിക്കാൻ അനുവദിക്കുക"],
  language: ["Jazyk", "ഭാഷ"],
  read: ["ChatGPT žádá o čtení docházky.", "ഹാജർ വിവരങ്ങൾ വായിക്കാൻ ChatGPT അനുമതി ചോദിക്കുന്നു."],
  manage: ["ChatGPT žádá o čtení a změny docházky a plánu směn.", "ഹാജറും ഷിഫ്റ്റ് പദ്ധതിയും വായിക്കാനും മാറ്റാനും ChatGPT അനുമതി ചോദിക്കുന്നു."],
  expired: ["Připojení vypršelo nebo se ho nepodařilo povolit.", "ബന്ധിപ്പിക്കാനുള്ള സമയം കഴിഞ്ഞു അല്ലെങ്കിൽ അനുമതി നൽകാനായില്ല."],
  missing: ["Chybí žádost o připojení.", "ബന്ധിപ്പിക്കാനുള്ള അഭ്യർത്ഥന ലഭ്യമല്ല."],
  invalid: ["Návratová adresa není platná.", "തിരിച്ചുപോകാനുള്ള വിലാസം അസാധുവാണ്."],
  finish: ["Dokončit připojení v ChatGPT", "ChatGPT-യിൽ ബന്ധിപ്പിക്കൽ പൂർത്തിയാക്കുക"],
};
const text = key => labels[key][language.value === "ml" ? 1 : 0];
let scopeKey;
let errorKey;
function renderLanguage() {
  document.documentElement.lang = language.value;
  document.title = document.querySelector("h1").textContent = text("title");
  document.getElementById("language-label").textContent = text("language");
  button.textContent = text("allow");
  if (scopeKey) scope.textContent = text(scopeKey);
  const link = status.querySelector("a");
  if (link) link.textContent = text("finish");
  else if (errorKey) status.textContent = text(errorKey);
}
function reportError(error) {
  errorKey = Object.hasOwn(labels, error.message) ? error.message : "expired";
  status.textContent = text(errorKey);
}
language.addEventListener("change", renderLanguage);
renderLanguage();

async function consent(action) {
  const response = await fetch("/sections/dochazka/oauth/consent", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ticket, action}),
  });
  if (!response.ok) throw new Error("expired");
  return response.json();
}

async function showScope() {
  try {
    if (!ticket) throw new Error("missing");
    const {manage} = await consent("inspect");
    scopeKey = manage ? "manage" : "read";
    scope.textContent = text(scopeKey);
    button.disabled = false;
  } catch (error) {
    reportError(error);
  }
}

button.addEventListener("click", async () => {
  button.disabled = true;
  try {
    const {redirect} = await consent("approve");
    const callback = new URL(redirect);
    if (callback.origin !== "https://chatgpt.com") throw new Error("invalid");
    const link = document.createElement("a");
    link.href = callback.href;
    link.textContent = text("finish");
    status.replaceChildren(link);
  } catch (error) {
    reportError(error);
    button.disabled = false;
  }
});

void showScope();
