const settingsForm = document.getElementById("settings-form");
const saveSettingsButton = settingsForm.querySelector('button[type="submit"]');
const settingsStatus = document.getElementById("save-status");
const criteriaGroups = [...settingsForm.querySelectorAll("[data-criteria]")];
const criterionTemplate = document.getElementById("criterion-template");
let editedDuringSave = false;

function criteriaEdited() {
  if (saveSettingsButton.getAttribute("aria-disabled") === "true") {
    editedDuringSave = true;
  } else {
    settingsStatus.textContent = "";
  }
}

for (const group of criteriaGroups) {
  const list = group.querySelector("ul");
  const entry = group.querySelector('input[type="text"]');
  const addButton = group.querySelector("[data-add-criterion]");

  function addCriterion() {
    const name = entry.value.trim().replace(/\s+/g, " ");
    if (!name) {
      settingsStatus.textContent = "Digite o nome do critério.";
      entry.focus();
      return;
    }
    const existing = [...list.querySelectorAll('input[type="checkbox"]')].find(
      (item) => item.value.normalize().toLowerCase() === name.normalize().toLowerCase()
    );
    if (existing) {
      existing.checked = true;
      existing.focus();
    } else {
      const item = criterionTemplate.content.cloneNode(true);
      const checkbox = item.querySelector("input");
      checkbox.value = name;
      checkbox.checked = true;
      item.querySelector("span").textContent = name;
      item.querySelector("button").setAttribute("aria-label", "Remover critério " + name);
      list.append(item);
      entry.focus();
    }
    entry.value = "";
    criteriaEdited();
  }

  addButton.addEventListener("click", addCriterion);
  entry.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      addCriterion();
    }
  });
  list.addEventListener("click", (event) => {
    const removeButton = event.target.closest("[data-remove-criterion]");
    if (!removeButton) return;
    const item = removeButton.closest("li");
    const focusTarget = item.nextElementSibling?.querySelector("input") || entry;
    item.remove();
    focusTarget.focus();
    criteriaEdited();
  });
}

settingsForm.addEventListener("input", criteriaEdited);
settingsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (saveSettingsButton.getAttribute("aria-disabled") === "true") return;

  const fields = new FormData(settingsForm);
  const settings = {
    enabled_sources: fields.getAll("enabled_sources"),
    publication_period: fields.get("publication_period"),
  };
  for (const group of criteriaGroups) {
    const options = [...group.querySelectorAll('input[type="checkbox"]')];
    settings[group.dataset.options] = options.map((item) => item.value);
    settings[group.dataset.criteria] = options.filter((item) => item.checked).map((item) => item.value);
  }

  editedDuringSave = false;
  saveSettingsButton.setAttribute("aria-disabled", "true");
  settingsStatus.textContent = "Salvando configurações…";
  try {
    const response = await fetch("/api/configuracoes", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    });
    if (!response.ok) throw new Error();
    if (!editedDuringSave) {
      window.location.assign("/?configuracoes=salvas#save-status");
      return;
    }
    settingsStatus.textContent = "Configurações salvas. Há alterações ainda não salvas.";
  } catch {
    settingsStatus.textContent = "Falha ao salvar as configurações. Tente novamente.";
  } finally {
    saveSettingsButton.removeAttribute("aria-disabled");
  }
});

const profileForm = document.getElementById("profile-form");
const saveProfileButton = profileForm.querySelector('button[type="submit"]');
const profileStatus = document.getElementById("profile-status");
const resumeInput = document.getElementById("resumes");

function readResume(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve({
      name: file.name,
      data: reader.result.split(",", 2)[1],
    }));
    reader.addEventListener("error", reject);
    reader.readAsDataURL(file);
  });
}

function profileError(message, field) {
  profileStatus.textContent = message;
  const input = document.getElementById(field || "");
  if (input) {
    input.setAttribute("aria-invalid", "true");
    input.focus();
  }
}

profileForm.addEventListener("input", (event) => {
  event.target.removeAttribute("aria-invalid");
  profileStatus.textContent = "";
});
profileForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (saveProfileButton.getAttribute("aria-disabled") === "true") return;
  const files = [...resumeInput.files];
  if (files.some((file) => file.size > 10 * 1024 * 1024)) {
    profileError("O limite de cada PDF é 10 MB.", "resumes");
    return;
  }
  const fields = new FormData(profileForm);
  saveProfileButton.setAttribute("aria-disabled", "true");
  profileStatus.textContent = "Salvando perfil…";
  try {
    const response = await fetch("/api/perfil", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        revision: Number(profileForm.dataset.revision),
        selection_condition: fields.get("selection_condition"),
        portfolio_url: fields.get("portfolio_url").trim() || null,
        remove_resumes: fields.getAll("remove-resume"),
        new_resumes: await Promise.all(files.map(readResume)),
      }),
    });
    if (response.ok) {
      window.history.replaceState(null, "", "/?perfil=salvo#perfil");
      window.location.reload();
      return;
    }
    const { field, message } = await response.json();
    profileError(message || "Falha ao salvar o perfil. Tente novamente.", field);
  } catch {
    profileError("Falha ao salvar o perfil. Tente novamente.");
  } finally {
    saveProfileButton.removeAttribute("aria-disabled");
  }
});
