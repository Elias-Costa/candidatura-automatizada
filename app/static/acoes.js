document.getElementById("resultado-da-acao")?.focus();

for (const form of document.querySelectorAll("form[data-pending]")) {
  const button = form.querySelector('button[type="submit"]');
  const status = document.getElementById(form.dataset.status);

  form.addEventListener("submit", (event) => {
    if (button.getAttribute("aria-disabled") === "true") {
      event.preventDefault();
      return;
    }
    button.setAttribute("aria-disabled", "true");
    status.textContent = form.dataset.pending;
  });

  window.addEventListener("pageshow", () => {
    button.removeAttribute("aria-disabled");
    status.textContent = "";
  });
}
