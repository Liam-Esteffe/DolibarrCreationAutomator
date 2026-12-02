const state = {
  token: sessionStorage.getItem("doli-token") || "",
  actor: sessionStorage.getItem("doli-actor") || "admin",
  role: "",
  selected: null,
  overview: null,
  timer: null,
};

const SERVER_STATUS = {
  online: "en ligne",
  offline: "hors ligne",
  degraded: "dégradé",
  unknown: "inconnu",
};

const INSTANCE_STATUS = {
  provisioning: "déploiement",
  running: "démarrée",
  stopped: "arrêtée",
  suspended: "suspendue",
  error: "erreur",
};

const EVENT_STATUS = {
  queued: "en file",
  running: "en cours",
  succeeded: "réussi",
  failed: "échoué",
};

const tokenInput = document.querySelector("#token");
const actorInput = document.querySelector("#actor");
const banner = document.querySelector("#banner");
const app = document.querySelector("#app");
actorInput.value = state.actor;

function showError(error) {
  banner.hidden = false;
  banner.textContent = error.message || String(error);
}

function clearError() {
  banner.hidden = true;
  banner.textContent = "";
}

function headers(extra) {
  return {
    Authorization: `Bearer ${state.token}`,
    "Content-Type": "application/json",
    "X-Actor": state.actor,
    ...extra,
  };
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: headers(options.headers || {}),
  });
  const text = await response.text();
  let body = null;
  if (text) {
    body = JSON.parse(text);
  }
  if (!response.ok) {
    const detail = body && body.detail ? body.detail : response.statusText;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return body;
}

function pill(status, labels) {
  const span = document.createElement("span");
  span.className = `pill ${status}`;
  span.textContent = (labels && labels[status]) || status;
  return span;
}

function table(columns, rows, onClick) {
  if (!rows.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Rien pour le moment.";
    return empty;
  }
  const element = document.createElement("table");
  const head = document.createElement("tr");
  columns.forEach((column) => {
    const cell = document.createElement("th");
    cell.textContent = column.label;
    head.appendChild(cell);
  });
  element.appendChild(head);
  rows.forEach((row) => {
    const line = document.createElement("tr");
    if (onClick) {
      line.addEventListener("click", () => onClick(row));
    }
    if (row.id && row.id === state.selected) {
      line.className = "selected";
    }
    if (row.active_task) {
      line.dataset.active = "1";
    }
    columns.forEach((column) => {
      const cell = document.createElement("td");
      const value = column.render(row, cell);
      if (value !== undefined) {
        cell.textContent = value;
      }
      line.appendChild(cell);
    });
    element.appendChild(line);
  });
  return element;
}

function render() {
  const data = state.overview;
  const servers = document.querySelector("#servers");
  const instances = document.querySelector("#instances");
  const timeline = document.querySelector("#timeline");
  const serverSelect = document.querySelector("#instance-form select[name=server_id]");
  servers.replaceChildren(table([
    { label: "Nom", render: (row) => row.name },
    { label: "Hôte", render: (row) => `${row.hostname}:${row.ssh_port}` },
    { label: "Driver", render: (row) => row.driver },
    { label: "État", render: (row, cell) => { cell.appendChild(pill(row.status, SERVER_STATUS)); } },
    { label: "Charge", render: (row) => row.cpu_load == null ? "—" : String(row.cpu_load) },
    { label: "Disque libre", render: (row) => row.disk_free_mb == null ? "—" : `${row.disk_free_mb} Mo` },
    { label: "Instances", render: (row) => String(row.instance_count) },
    {
      label: "",
      render: (row, cell) => {
        const probe = document.createElement("button");
        probe.type = "button";
        probe.className = "secondary";
        probe.textContent = "Sonder";
        probe.addEventListener("click", (event) => {
          event.stopPropagation();
          act(() => api(`/api/servers/${row.id}/probe`, { method: "POST" }));
        });
        cell.appendChild(probe);
        if (state.role === "admin") {
          const remove = document.createElement("button");
          remove.type = "button";
          remove.className = "danger";
          remove.textContent = "Retirer";
          remove.addEventListener("click", (event) => {
            event.stopPropagation();
            if (!window.confirm(`Retirer le serveur ${row.name} ?`)) return;
            act(() => api(`/api/servers/${row.id}`, { method: "DELETE" }));
          });
          cell.appendChild(remove);
        }
      },
    },
  ], data.servers));

  const previous = serverSelect.value;
  serverSelect.replaceChildren();
  data.servers.filter((server) => server.driver === "local").forEach((server) => {
    const option = document.createElement("option");
    option.value = server.id;
    option.textContent = server.name;
    serverSelect.appendChild(option);
  });
  if ([...serverSelect.options].some((option) => option.value === previous)) {
    serverSelect.value = previous;
  }

  instances.replaceChildren(table([
    { label: "Client", render: (row) => row.client_name },
    { label: "Domaine", render: (row) => row.domain },
    { label: "Version", render: (row) => row.dolibarr_version },
    { label: "État", render: (row, cell) => { cell.appendChild(pill(row.status, INSTANCE_STATUS)); } },
    {
      label: "Tâche",
      render: (row, cell) => {
        if (!row.active_task) return "—";
        const progress = document.createElement("progress");
        progress.max = 100;
        progress.value = row.active_task.progress;
        cell.appendChild(progress);
        cell.append(` ${row.active_task.progress}%`);
      },
    },
  ], data.instances, (row) => {
    state.selected = row.id;
    render();
  }));

  const selected = data.instances.find((item) => item.id === state.selected);
  const actions = document.querySelector("#action-form");
  actions.hidden = !selected;
  if (selected) {
    document.querySelector("#selected-label").textContent = selected.domain;
    const backupSelect = document.querySelector("#backup-id");
    const currentBackup = backupSelect.value;
    backupSelect.replaceChildren();
    data.backups.filter((item) => item.instance_id === selected.id && item.status === "succeeded").forEach((item) => {
      const option = document.createElement("option");
      option.value = item.id;
      option.textContent = `${new Date(item.created_at).toLocaleString("fr-FR", { timeZone: "Europe/Paris" })} · ${item.size_bytes} o`;
      backupSelect.appendChild(option);
    });
    if ([...backupSelect.options].some((option) => option.value === currentBackup)) {
      backupSelect.value = currentBackup;
    }
  }

  timeline.replaceChildren(table([
    {
      label: "Date",
      render: (row) => new Date(row.created_at).toLocaleString("fr-FR", { timeZone: "Europe/Paris" }),
    },
    { label: "Auteur", render: (row) => row.actor },
    { label: "Action", render: (row) => row.summary },
    { label: "Statut", render: (row, cell) => { cell.appendChild(pill(row.status, EVENT_STATUS)); } },
    {
      label: "Journal",
      render: (row, cell) => {
        if (row.error) {
          const error = document.createElement("p");
          error.className = "log";
          error.textContent = row.error;
          cell.appendChild(error);
        }
        (row.logs || []).slice(-4).forEach((log) => {
          const line = document.createElement("p");
          line.className = "log";
          line.textContent = `${log.level}: ${log.message}`;
          cell.appendChild(line);
        });
      },
    },
  ], data.events));
}

async function refresh() {
  state.overview = await api("/api/overview");
  render();
  const busy = state.overview.instances.some((item) => item.active_task) || state.overview.events.some((item) => item.status === "running");
  if (busy) schedule();
  else if (state.timer) {
    clearInterval(state.timer);
    state.timer = null;
  }
}

function schedule() {
  if (state.timer) return;
  state.timer = setInterval(() => {
    refresh().catch(showError);
  }, 1000);
}

async function act(work) {
  clearError();
  try {
    await work();
    await refresh();
  } catch (error) {
    showError(error);
  }
}

document.querySelector("#session-form").addEventListener("submit", (event) => {
  event.preventDefault();
  state.token = tokenInput.value.trim();
  state.actor = actorInput.value.trim();
  sessionStorage.setItem("doli-token", state.token);
  sessionStorage.setItem("doli-actor", state.actor);
  tokenInput.value = "";
  act(async () => {
    const me = await api("/api/me");
    state.role = me.role;
    document.querySelector("#who").textContent = `${me.actor} · ${me.role}`;
    app.hidden = false;
    await refresh();
  });
});

document.querySelector("#server-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form).entries());
  payload.ssh_port = Number(payload.ssh_port);
  act(async () => {
    await api("/api/servers", { method: "POST", body: JSON.stringify(payload) });
    form.reset();
    form.ssh_user.value = "deploy";
    form.ssh_port.value = "22";
    form.driver.value = "local";
  });
});

document.querySelector("#instance-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form).entries());
  payload.modules = payload.modules.split(",").map((item) => item.trim()).filter(Boolean);
  act(async () => {
    await api("/api/instances", {
      method: "POST",
      body: JSON.stringify(payload),
      headers: { "Idempotency-Key": crypto.randomUUID() },
    });
    form.admin_password.value = "";
  });
});

document.querySelector("#action-form").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button || !state.selected) return;
  const action = button.dataset.action;
  const key = crypto.randomUUID();
  act(async () => {
    if (action === "update") {
      await api(`/api/instances/${state.selected}/update`, {
        method: "POST",
        headers: { "Idempotency-Key": key },
        body: JSON.stringify({ dolibarr_version: document.querySelector("#next-version").value }),
      });
      return;
    }
    if (action === "restore") {
      const backupId = document.querySelector("#backup-id").value;
      if (!backupId) throw new Error("Aucune sauvegarde à restaurer");
      await api(`/api/instances/${state.selected}/backups/${backupId}/restore`, {
        method: "POST",
        headers: { "Idempotency-Key": key },
      });
      return;
    }
    await api(`/api/instances/${state.selected}/${action === "backup" ? "backups" : action}`, {
      method: "POST",
      headers: { "Idempotency-Key": key },
    });
  });
});

if (state.token) {
  tokenInput.value = state.token;
  document.querySelector("#session-form").requestSubmit();
}
