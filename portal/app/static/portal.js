const app = document.querySelector("#app");
const state = { user: null, plans: [], contracts: [], services: [], proofs: [], users: [], tickets: [], audit: [], settings: {}, serviceSockets: {}, selectedServiceId: null, serviceTab: "overview", customerTab: "overview", adminTab: "overview", authMode: "login", authEmail: "", authNotice: "", resetToken: "" };

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
const money = (cents, currency) => new Intl.NumberFormat("es", { style: "currency", currency }).format(cents / 100);
const date = (value) => value ? new Date(value).toLocaleDateString("es") : "Pendiente de activación";
const statusName = (value) => ({ pending: "Pago pendiente", active: "Activo", suspended: "Suspendido", cancelled: "Cancelado", expired: "Vencido" }[value] ?? value);
const proofStatusName = (value) => ({ pending: "En revisión", accepted: "Revisado", rejected: "Rechazado" }[value] ?? value);
const ticketStatusName = (value) => ({ open: "Abierto", waiting_customer: "Esperando cliente", waiting_support: "Esperando soporte", resolved: "Resuelto", closed: "Cerrado" }[value] ?? value);

async function api(path, options = {}) {
  const isFormData = options.body instanceof FormData;
  const response = await fetch(path, { credentials: "same-origin", ...options, headers: { ...(options.body && !isFormData ? { "Content-Type": "application/json" } : {}), ...(options.headers ?? {}) } });
  if (response.status === 204) return null;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) { const error = new Error(body.detail ?? "No se pudo completar la solicitud."); error.status = response.status; throw error; }
  return body;
}

function showMessage(selector, message) {
  const element = document.querySelector(selector);
  if (element) { element.textContent = message; element.classList.remove("hidden"); }
}

function closeServiceSockets() {
  for (const socket of Object.values(state.serviceSockets)) {
    if (socket.readyState < WebSocket.CLOSING) socket.close(1000, "Portal session ended");
  }
  state.serviceSockets = {};
}

function renderAuth() {
  closeServiceSockets();
  const mode = state.authMode;
  const title = { login: "Accede a tu cuenta", register: "Crea tu cuenta", forgot: "Recupera tu acceso", reset: "Crea una contraseña nueva" }[mode];
  const submitText = { login: "Entrar al portal", register: "Crear cuenta", forgot: "Enviar enlace", reset: "Guardar contraseña" }[mode];
  const showsEmail = mode !== "reset";
  const showsPassword = mode === "login" || mode === "register" || mode === "reset";
  app.innerHTML = `<section class="auth-card"><div class="brand-mark">H</div><div class="eyebrow">BYTEIN HOSTING · PORTAL</div><h2>${title}</h2><p class="subtle">Consulta planes, solicita hosting y revisa los ciclos de tus contratos.</p>${mode === "login" || mode === "register" ? `<div class="tabs"><button data-mode="login" class="${mode === "login" ? "active" : ""}">Iniciar sesión</button><button data-mode="register" class="${mode === "register" ? "active" : ""}">Registrarme</button></div>` : `<button type="button" class="auth-text-button" data-mode="login">← Volver al inicio de sesión</button>`}<div class="notice ${state.authNotice ? "" : "hidden"}" data-auth-notice>${escapeHtml(state.authNotice)}</div><form id="auth-form">${mode === "register" ? `<label class="field">Nombre<input name="display_name" required minlength="2" maxlength="80" autocomplete="name"></label>` : ""}${showsEmail ? `<label class="field">Correo<input name="email" type="email" required maxlength="320" autocomplete="email" value="${escapeHtml(state.authEmail ?? "")}"></label>` : ""}${mode === "reset" ? `<input type="hidden" name="token" value="${escapeHtml(state.resetToken)}">` : ""}${showsPassword ? `<label class="field">${mode === "reset" ? "Nueva contraseña" : "Contraseña"}<input name="password" type="password" required minlength="${mode === "register" || mode === "reset" ? 12 : 1}" maxlength="128" autocomplete="${mode === "login" ? "current-password" : "new-password"}"></label>` : ""}${mode === "reset" ? `<label class="field">Repite la contraseña<input name="password_confirm" type="password" required minlength="12" maxlength="128" autocomplete="new-password"></label>` : ""}<div class="error hidden" data-error role="alert"></div><button class="button wide" type="submit">${submitText}</button></form>${mode === "login" ? `<button type="button" class="auth-text-button" data-mode="forgot">¿Olvidaste tu contraseña?</button><button type="button" class="auth-text-button hidden" id="resend-verification">Reenviar correo de verificación</button>` : ""}<p class="small-muted">Las credenciales del portal son distintas de las del Panel de servidores.</p></section>`;
  app.querySelectorAll("[data-mode]").forEach((button) => button.addEventListener("click", () => { state.authMode = button.dataset.mode; state.authNotice = ""; renderAuth(); }));
  app.querySelector("#resend-verification")?.addEventListener("click", async () => {
    const email = app.querySelector('[name="email"]').value;
    if (!email) { showMessage("[data-error]", "Escribe tu correo primero."); return; }
    try { await api("/api/auth/resend-verification", { method: "POST", body: JSON.stringify({ email }) }); showMessage("[data-auth-notice]", "Si la cuenta necesita verificación, enviaremos un nuevo enlace."); }
    catch (error) { showMessage("[data-error]", error.message); }
  });
  app.querySelector("#auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget).entries());
    if (values.email) state.authEmail = values.email;
    try {
      if (mode === "register") {
        await api("/api/auth/register", { method: "POST", body: JSON.stringify(values) });
        state.authEmail = values.email;
        state.authMode = "login";
        state.authNotice = "Cuenta creada. Revisa tu correo para verificarla antes de iniciar sesión.";
        renderAuth();
      } else if (mode === "login") {
        state.authEmail = values.email;
        state.user = await api("/api/auth/login", { method: "POST", body: JSON.stringify(values) });
        await renderPortal();
      } else if (mode === "forgot") {
        await api("/api/auth/password/request", { method: "POST", body: JSON.stringify(values) });
        state.authEmail = values.email;
        state.authMode = "login";
        state.authNotice = "Si existe una cuenta verificada con ese correo, enviaremos instrucciones para restablecer la contraseña.";
        renderAuth();
      } else {
        if (values.password !== values.password_confirm) { showMessage("[data-error]", "Las contraseñas no coinciden."); return; }
        await api("/api/auth/password/reset", { method: "POST", body: JSON.stringify({ token: values.token, password: values.password }) });
        history.replaceState(null, "", "/");
        state.resetToken = "";
        state.authMode = "login";
        state.authNotice = "Contraseña actualizada. Ya puedes iniciar sesión.";
        renderAuth();
      }
    } catch (error) {
      showMessage("[data-error]", error.message);
      if (mode === "login" && error.status === 403) app.querySelector("#resend-verification")?.classList.remove("hidden");
    }
  });
}

function renderHeader() {
  const isAdmin = state.user.role === "admin";
  const isSupport = state.user.role === "support";
  const pageTitles = { overview: "Resumen", catalog: "Planes disponibles", contracts: "Contratos y pagos", proofs: "Comprobantes", services: "Servicios alojados", plans: "Catálogo de planes", users: "Clientes y cuentas", support: "Soporte", security: "Seguridad de la cuenta", audit: "Actividad reciente" };
  const nav = isAdmin
    ? `<div class="nav-label">PLATAFORMA</div><button class="nav-item ${state.adminTab === "overview" ? "active" : ""}" data-admin-tab="overview"><span>▦</span><span class="nav-text">Resumen</span></button><div class="nav-label">GESTIÓN COMERCIAL</div><button class="nav-item ${state.adminTab === "contracts" ? "active" : ""}" data-admin-tab="contracts"><span>◷</span><span class="nav-text">Contratos y pagos</span></button><button class="nav-item ${state.adminTab === "proofs" ? "active" : ""}" data-admin-tab="proofs"><span>▧</span><span class="nav-text">Comprobantes</span></button><button class="nav-item ${state.adminTab === "services" ? "active" : ""}" data-admin-tab="services"><span>⌘</span><span class="nav-text">Servicios alojados</span></button><button class="nav-item ${state.adminTab === "users" ? "active" : ""}" data-admin-tab="users"><span>◉</span><span class="nav-text">Clientes y cuentas</span></button><button class="nav-item ${state.adminTab === "plans" ? "active" : ""}" data-admin-tab="plans"><span>▤</span><span class="nav-text">Planes</span></button><button class="nav-item ${state.adminTab === "support" ? "active" : ""}" data-admin-tab="support"><span>✉</span><span class="nav-text">Soporte</span></button><button class="nav-item ${state.adminTab === "audit" ? "active" : ""}" data-admin-tab="audit"><span>⌁</span><span class="nav-text">Auditoría</span></button><div class="nav-label">CUENTA</div><button class="nav-item ${state.adminTab === "security" ? "active" : ""}" data-admin-tab="security"><span>♙</span><span class="nav-text">Seguridad</span></button>`
    : isSupport
      ? `<div class="nav-label">ATENCIÓN</div><button class="nav-item active" data-admin-tab="support"><span>✉</span><span class="nav-text">Tickets de soporte</span></button><div class="nav-label">CUENTA</div><a class="nav-item" href="#security"><span>♙</span><span class="nav-text">Seguridad</span></a>`
      : `<div class="nav-label">TU CUENTA</div><button class="nav-item ${state.customerTab === "overview" ? "active" : ""}" data-customer-tab="overview"><span>▦</span><span class="nav-text">Resumen</span></button><button class="nav-item ${state.customerTab === "catalog" ? "active" : ""}" data-customer-tab="catalog"><span>▤</span><span class="nav-text">Planes disponibles</span></button><button class="nav-item ${state.customerTab === "contracts" ? "active" : ""}" data-customer-tab="contracts"><span>◷</span><span class="nav-text">Contratos y pagos</span></button><button class="nav-item ${state.customerTab === "services" ? "active" : ""}" data-customer-tab="services"><span>⌘</span><span class="nav-text">Mis servicios</span></button><button class="nav-item ${state.customerTab === "support" ? "active" : ""}" data-customer-tab="support"><span>✉</span><span class="nav-text">Soporte</span></button><button class="nav-item ${state.customerTab === "security" ? "active" : ""}" data-customer-tab="security"><span>♙</span><span class="nav-text">Seguridad</span></button>`;
  const title = isAdmin ? pageTitles[state.adminTab] : isSupport ? "Tickets de soporte" : pageTitles[state.customerTab] ?? "Tu espacio de hosting";
  const subtitle = isAdmin ? "Gestiona clientes, ofertas, solicitudes y servicios de ByteIN Hosting." : isSupport ? "Atiende las consultas de clientes de ByteIN Hosting." : "Planes, recursos y ciclos de servicio de tu cuenta.";
  return `<div class="hosting-shell"><aside class="admin-sidebar"><a class="portal-brand" href="/"><span class="portal-brand-mark">H</span><span class="portal-brand-copy"><strong>ByteIN</strong><small>HOSTING</small></span></a>${nav}<div class="sidebar-bottom"><span class="avatar">${escapeHtml((state.user.display_name || state.user.email)[0].toUpperCase())}</span><div class="sidebar-account"><strong>${escapeHtml(state.user.display_name)}</strong><small>${isAdmin ? "Administración" : isSupport ? "Soporte" : "Cliente"}</small></div><button class="logout-button" id="logout" title="Cerrar sesión" aria-label="Cerrar sesión">↪</button></div></aside><main class="admin-content"><header class="admin-topbar"><span>ByteIN <b>/</b> Hosting <b>/</b> ${escapeHtml(title)}</span><div class="portal-topbar-meta"><span><i></i>PORTAL COMERCIAL</span></div></header><div class="admin-heading"><div><div class="eyebrow">${isAdmin ? "ADMINISTRACIÓN BYTEIN" : isSupport ? "SOPORTE BYTEIN" : "CENTRO DE HOSTING"}</div><h1>${escapeHtml(title)}</h1><p>${escapeHtml(subtitle)}</p></div><span class="admin-local-tag">${isAdmin ? "OPERACIÓN" : isSupport ? "ATENCIÓN" : "CUENTA CLIENTE"}</span></div>`;
}

function renderTicketCards(isStaff) {
  if (!state.tickets.length) return `<div class="empty-card">${isStaff ? "No hay tickets de soporte." : "Todavía no has creado solicitudes de soporte."}</div>`;
  return `<div class="ticket-list">${state.tickets.map((ticket) => `<article class="panel ticket-card"><details><summary><span><strong>${escapeHtml(ticket.subject)}</strong><small>${isStaff ? `${escapeHtml(ticket.user_email)} · ` : ""}${new Date(ticket.updated_at).toLocaleString("es")}${ticket.assigned_to_name ? ` · Asignado a ${escapeHtml(ticket.assigned_to_name)}` : ""}</small></span><span class="state ${ticket.status}">${ticketStatusName(ticket.status)}</span></summary><div class="ticket-messages">${ticket.messages.map((message) => `<div class="ticket-message"><div><strong>${escapeHtml(message.sender_name)}</strong><span>${escapeHtml(message.sender_role)}</span><time>${new Date(message.created_at).toLocaleString("es")}</time></div><p>${escapeHtml(message.body).replace(/\n/g, "<br>")}</p></div>`).join("")}</div>${ticket.status !== "closed" ? `<form class="ticket-reply-form" data-ticket-reply="${ticket.id}"><label class="field">Responder<textarea name="body" required maxlength="8000" rows="3"></textarea></label><button class="button" type="submit">Enviar respuesta</button></form>` : `<p class="small-muted">Este ticket está cerrado.</p>`}${isStaff ? `<div class="ticket-management"><form data-ticket-status-form="${ticket.id}"><label class="field">Estado<select name="status"><option value="open" ${ticket.status === "open" ? "selected" : ""}>Abierto</option><option value="waiting_customer" ${ticket.status === "waiting_customer" ? "selected" : ""}>Esperando cliente</option><option value="waiting_support" ${ticket.status === "waiting_support" ? "selected" : ""}>Esperando soporte</option><option value="resolved" ${ticket.status === "resolved" ? "selected" : ""}>Resuelto</option>${state.user.role === "admin" ? `<option value="closed" ${ticket.status === "closed" ? "selected" : ""}>Cerrado</option>` : ""}</select></label><button class="quiet-button" type="submit">Actualizar estado</button></form>${state.user.role === "admin" ? `<form data-ticket-assign-form="${ticket.id}"><label class="field">Asignar a<select name="assigned_to"><option value="">Sin asignar</option>${state.users.filter((user) => user.role === "support" && user.is_active).map((user) => `<option value="${user.id}" ${ticket.assigned_to === user.id ? "selected" : ""}>${escapeHtml(user.display_name || user.email)}</option>`).join("")}</select></label><button class="quiet-button" type="submit">Guardar asignación</button></form>` : ""}</div>` : ""}</details></article>`).join("")}</div>`;
}

function renderSupportPortal() {
  return `${renderHeader()}<div class="notice hidden" data-notice></div><div class="error hidden" data-error role="alert"></div><section class="panel support-panel"><div class="section-head"><div><div class="eyebrow">BUZÓN DE SOPORTE</div><h2>Solicitudes de clientes</h2><p>Responde y actualiza el estado de los tickets.</p></div></div>${renderTicketCards(true)}</section>${renderSecuritySection()}</main></div>`;
}

function renderPlanEditForm(plan) {
  return `<details class="plan-edit-details"><summary>Editar recursos y precio</summary><form data-edit-plan="${plan.id}" class="plan-edit-form"><label class="field">Nombre<input name="name" value="${escapeHtml(plan.name)}" required minlength="2" maxlength="80"></label><label class="field">Descripción<textarea name="description" maxlength="500" rows="2">${escapeHtml(plan.description)}</textarea></label><label class="field">Servicios<input name="service_slots" type="number" min="1" max="100" value="${plan.service_slots}" required></label><label class="field">RAM · MiB<input name="memory_limit_mib" type="number" min="128" max="65536" value="${plan.memory_limit_mib}" required></label><label class="field">Disco · GiB<input name="disk_limit_gib" type="number" min="1" max="1000" value="${plan.disk_limit_gib}" required></label><label class="field">Backups<input name="backup_slots" type="number" min="0" max="100" value="${plan.backup_slots}" required></label><label class="field">CPU · %<input name="cpu_limit_percent" type="number" min="1" max="6400" value="${plan.cpu_limit_percent ?? 100}" required></label><label class="field">Precio mensual · centavos<input name="monthly_price_cents" type="number" min="0" value="${plan.monthly_price_cents}" required></label><label class="field">Moneda<input name="currency" value="${plan.currency}" minlength="3" maxlength="3" required></label><label class="field">Duración · meses<input name="duration_months" type="number" min="1" max="24" value="${plan.duration_months}" required></label><button class="button" type="submit">Guardar cambios</button></form></details>`;
}

function renderSecuritySection() {
  return `<section id="security" class="panel security-panel"><div class="section-head"><div><div class="eyebrow">SEGURIDAD DE LA CUENTA</div><h2>Cambiar contraseña</h2><p>La nueva contraseña debe tener al menos 12 caracteres. Las demás sesiones se cerrarán.</p></div></div><form id="password-change-form" class="security-form"><label class="field">Contraseña actual<input name="current_password" type="password" required autocomplete="current-password"></label><label class="field">Nueva contraseña<input name="new_password" type="password" required minlength="12" maxlength="128" autocomplete="new-password"></label><label class="field">Repite la nueva contraseña<input name="password_confirm" type="password" required minlength="12" maxlength="128" autocomplete="new-password"></label><button class="button" type="submit">Actualizar contraseña</button></form></section>`;
}

function renderHostedServiceDetail(service) {
  const tabs = [
    ["overview", "Resumen"],
    ["files", "Archivos y carga"],
    ["console", "Consola"],
    ["startup", "Inicio y variables"],
    ["backups", "Backups"],
    ["settings", "Configuración"],
  ];
  const id = escapeHtml(service.id);
  const content = !state.settings.client_management_enabled
    ? `<section class="panel"><h2>Gestión integrada no disponible</h2><p>El equipo debe configurar la conexión Client API para habilitar estas herramientas.</p><a class="button service-open-link" href="${escapeHtml(service.pterodactyl_url || "#")}" target="_blank" rel="noopener noreferrer">Abrir Panel Pterodactyl ↗</a></section>`
    : state.serviceTab === "files"
      ? `<section class="panel service-tab-panel"><div class="section-head"><div><div class="eyebrow">ARCHIVOS DEL SERVICIO</div><h2>Sube o administra los archivos de tu bot</h2><p>Sube un ZIP del proyecto para extraerlo en el slot, o carga archivos directamente en la carpeta indicada.</p></div></div><div class="service-file-tools"><label class="field">Carpeta del servidor<input data-service-directory="${id}" value="/"></label><button class="quiet-button" data-service-list-files="${id}">Abrir carpeta</button></div><div class="service-file-browser" data-service-files="${id}">Pulsa “Abrir carpeta” para listar los archivos del servidor.</div><form class="service-upload-form" data-service-upload-form="${id}"><h3>Subir proyecto o archivos</h3><label class="field">Destino<input name="directory" value="/"></label><label class="field">Selecciona archivos<input name="files" type="file" multiple required></label><small>ZIP/TAR compatibles: podrás extraerlos después de subirlos. Tamaño máximo predeterminado: 100 MiB por archivo.</small><button class="button" type="submit">Subir al servidor</button><progress data-service-upload-progress="${id}" max="100" value="0" hidden></progress><pre class="service-output" data-service-upload-result="${id}"></pre></form><div class="service-editor"><h3>Editor de archivo</h3><div class="service-file-tools"><label class="field">Ruta del archivo<input data-service-file="${id}" placeholder="Ej. package.json"></label><button class="quiet-button" data-service-load-file="${id}">Abrir archivo</button><textarea data-service-file-content="${id}" rows="14" spellcheck="false" placeholder="Selecciona o indica un archivo de texto"></textarea><button class="button" data-service-save-file="${id}">Guardar cambios</button></div></div></section>`
      : state.serviceTab === "console"
        ? `<section class="panel service-tab-panel"><div class="section-head"><div><div class="eyebrow">CONSOLA EN VIVO</div><h2>Consola del servidor</h2><p>Conecta con Wings para ver la salida y enviar comandos.</p></div><button class="button" data-service-console-connect="${id}">Conectar consola</button></div><pre class="service-output service-console" data-service-console="${id}">Conecta la consola para ver la salida del proceso.</pre><form class="service-console-form" data-service-console-form="${id}"><input name="command" required autocomplete="off" placeholder="Escribe un comando para el bot"><button class="quiet-button" type="submit">Enviar</button></form></section>`
        : state.serviceTab === "startup"
          ? `<section class="panel service-tab-panel"><div class="section-head"><div><div class="eyebrow">INICIO DEL BOT</div><h2>Variables y arranque</h2><p>Actualiza las variables que utiliza el runtime al iniciar el servicio.</p></div><button class="quiet-button" data-service-refresh="${id}">Leer configuración</button></div><pre class="service-output" data-service-status="${id}">Pulsa “Leer configuración” para consultar el runtime y el estado.</pre><form class="service-variable-form" data-service-variable-form="${id}"><label class="field">Nombre de variable<input data-service-variable-key="${id}" required placeholder="Ej. BOT_TOKEN"></label><label class="field">Valor<input data-service-variable-value="${id}" maxlength="4096"></label><button class="button" data-service-update-variable="${id}" type="button">Guardar variable</button></form></section>`
          : state.serviceTab === "backups"
            ? `<section class="panel service-tab-panel"><div class="section-head"><div><div class="eyebrow">COPIAS DE SEGURIDAD</div><h2>Backups de este servicio</h2><p>Crea y consulta copias de los archivos de tu servidor.</p></div><button class="button" data-service-create-backup="${id}">＋ Crear backup</button></div><pre class="service-output" data-service-backups="${id}">Pulsa “Ver backups” para consultar las copias disponibles.</pre><button class="quiet-button" data-service-list-backups="${id}">Ver backups</button></section>`
            : state.serviceTab === "settings"
              ? `<section class="panel service-tab-panel"><div class="eyebrow">RECURSOS DEL PLAN</div><h2>Configuración del servicio</h2><dl class="service-settings-list"><dt>Runtime</dt><dd>${service.runtime === "node" ? "Node.js 22" : "Python 3.12"}</dd><dt>Memoria RAM</dt><dd>${service.memory_limit_mib} MiB</dd><dt>Disco</dt><dd>${service.disk_limit_gib} GiB</dd><dt>Backups permitidos</dt><dd>${service.backup_slots}</dd><dt>Estado</dt><dd>${escapeHtml(service.status)}</dd></dl>${service.pterodactyl_url ? `<a class="button service-open-link" href="${escapeHtml(service.pterodactyl_url)}" target="_blank" rel="noopener noreferrer">Abrir Panel Pterodactyl ↗</a>` : ""}</section>`
              : `<section class="panel service-tab-panel"><div class="service-detail-heading"><div><div class="eyebrow">SERVICIO DE HOSTING</div><h2>${escapeHtml(service.name)}</h2><p>${service.runtime === "node" ? "Node.js 22" : "Python 3.12"} · ${service.memory_limit_mib} MiB RAM · ${service.disk_limit_gib} GiB disco</p></div><span class="state ${service.status === "ready" ? "active" : "pending"}">${escapeHtml(service.status)}</span></div><div class="service-power-actions">${[["start", "▶ Iniciar"], ["restart", "↻ Reiniciar"], ["stop", "■ Detener"]].map(([signal, label]) => `<button class="quiet-button" data-service-power="${id}" data-signal="${signal}">${label}</button>`).join("")}<button class="quiet-button" data-service-refresh="${id}">Actualizar estado</button></div><pre class="service-output" data-service-status="${id}">Pulsa “Actualizar estado” para consultar uso y configuración.</pre>${service.provisioning_error ? `<p class="error">${escapeHtml(service.provisioning_error)}</p>` : ""}</section>`;

  return `${renderHeader()}<div class="notice hidden" data-notice></div><div class="error hidden" data-error role="alert"></div><button class="back-link" data-back-to-services>← Volver a mis servicios</button><div class="service-detail-shell"><nav class="service-tabs" aria-label="Opciones del servicio">${tabs.map(([tab, label]) => `<button type="button" data-service-tab="${tab}" class="${state.serviceTab === tab ? "active" : ""}">${label}</button>`).join("")}</nav>${content}</div><footer class="portal-footer">BYTEIN HOSTING <b>·</b> ${escapeHtml(service.name)}</footer></main></div>`;
}

function renderCustomer() {
  if (state.selectedServiceId) {
    const selectedService = state.services.find((service) => service.id === state.selectedServiceId);
    if (selectedService) return renderHostedServiceDetail(selectedService);
    state.selectedServiceId = null;
  }
  const planCards = state.plans.length ? state.plans.map((plan) => `<article class="plan-card"><div class="eyebrow">PLAN BYTEIN HOSTING</div><h3>${escapeHtml(plan.name)}</h3><p class="desc">${escapeHtml(plan.description || "Recursos administrados desde ByteIN Hosting.")}</p><div class="price">${money(plan.monthly_price_cents, plan.currency)} <small>/ mes</small></div><div class="total">Ciclo de ${plan.duration_months} ${plan.duration_months === 1 ? "mes" : "meses"} · Total ${money(plan.monthly_price_cents * plan.duration_months, plan.currency)}</div><div class="specs"><span><b>Servicios</b>${plan.service_slots}</span><span><b>RAM por servicio</b>${plan.memory_limit_mib} MiB</span><span><b>Disco por servicio</b>${plan.disk_limit_gib} GiB</span><span><b>CPU por servicio</b>${plan.cpu_limit_percent ?? 100}%</span><span><b>Backups por servicio</b>${plan.backup_slots}</span></div><button class="button wide" data-request-plan="${plan.id}">Solicitar este plan</button></article>`).join("") : `<div class="empty-card">Aún no hay planes publicados. Vuelve pronto o contacta con el equipo.</div>`;
  const contracts = state.contracts.length ? state.contracts.map((contract) => {
    const capacity = contract.service_slots + contract.extra_service_slots;
    const proof = contract.payment_proof;
    const proofLink = proof ? `<p>Comprobante: <strong>${proofStatusName(proof.status)}</strong> · ${escapeHtml(proof.original_name)} · <a href="/api/payment-proofs/${proof.id}/download">Descargar</a>${proof.review_note ? ` · ${escapeHtml(proof.review_note)}` : ""}</p>` : "";
    const proofForm = contract.status === "pending" && contract.payment_status === "pending" && (!proof || proof.status === "rejected")
      ? `<form data-proof-form data-contract-id="${contract.id}" class="proof-upload-form"><label class="field">Comprobante · PDF, PNG o JPEG · máximo 5 MiB<input name="file" type="file" accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" required></label><button class="quiet-button" type="submit">Enviar comprobante</button></form>`
      : "";
    const receiptLink = contract.payment_status === "paid" ? `<a class="button service-open-link" href="/api/contracts/${contract.id}/receipt" target="_blank" rel="noopener noreferrer">Descargar recibo ↗</a>` : "";
    const serviceForm = contract.status === "active" && contract.available_services > 0
       ? `<details class="service-create-details"><summary>Crear servicio · ${contract.available_services} plaza(s) libre(s)</summary>${state.settings.provisioning_enabled ? `<form data-service-form data-contract-id="${contract.id}" class="service-create-form"><label class="field">Nombre del servicio<input name="name" required minlength="2" maxlength="80" placeholder="Mi bot"></label><label class="field">Runtime<select name="runtime"><option value="node">Node.js 22</option><option value="python">Python 3.12</option></select></label><button class="button" type="submit">Crear servicio</button></form>` : `<p class="small-muted">Tu plaza está activa, pero aún no se puede crear el servidor. Administración debe configurar la Application API de Pterodactyl y los Eggs Node.js/Python. Cuando el servidor esté aprovisionado, podrás subir aquí el proyecto.</p>`}</details>`
      : "";
    return `<article class="contract-card"><div><h3>${escapeHtml(contract.plan_name)} · ${capacity} ${capacity === 1 ? "servicio" : "servicios"}</h3><p>${money(contract.amount_cents, contract.currency)} · ${contract.duration_months} ${contract.duration_months === 1 ? "mes" : "meses"} · Pago: ${contract.payment_status === "paid" ? "confirmado" : "pendiente"}</p><p>${contract.starts_at ? `Inicio: ${date(contract.starts_at)} · Vence: ${date(contract.expires_at)}` : "El ciclo comienza cuando administración confirma el pago."}</p><p>${contract.used_services} / ${capacity} plazas usadas</p>${proofLink}${proofForm}${receiptLink}${serviceForm}</div><span class="state ${contract.status}">${statusName(contract.status)}</span></article>`;
  }).join("") : `<div class="empty-card">Todavía no tienes contratos. Elige un plan para iniciar una solicitud.</div>`;
  const paymentInstructions = state.settings.payment_instructions ? escapeHtml(state.settings.payment_instructions).replace(/\n/g, "<br>") : "La solicitud quedará pendiente. El equipo de ByteIN te compartirá las instrucciones de pago y confirmará el pago manualmente.";
  const hasProvisionableContract = state.contracts.some((contract) => contract.status === "active" && contract.available_services > 0);
  const services = state.services.length ? state.services.map((service) => {
    const management = service.status === "ready" && state.settings.client_management_enabled ? `<details class="service-management"><summary>Administrar servidor</summary><div class="service-management-body"><div class="service-power-actions">${["start", "restart", "stop", "kill"].map((signal) => `<button class="quiet-button" data-service-power="${service.id}" data-signal="${signal}">${{ start: "Iniciar", restart: "Reiniciar", stop: "Detener", kill: "Forzar apagado" }[signal]}</button>`).join("")}<button class="quiet-button" data-service-refresh="${service.id}">Actualizar estado</button><button class="quiet-button" data-service-console-connect="${service.id}">Conectar consola</button></div><pre class="service-output" data-service-status="${service.id}">Carga el estado para ver recursos y variables de inicio.</pre><pre class="service-output service-console" data-service-console="${service.id}">Conecta la consola para ver la salida.</pre><form class="service-console-form" data-service-console-form="${service.id}"><input name="command" required autocomplete="off" placeholder="Comando de consola"><button class="quiet-button" type="submit">Enviar</button></form><h4>Subir bot o archivos</h4><form class="service-upload-form" data-service-upload-form="${service.id}"><label class="field">Destino en el slot<input name="directory" value="/"></label><label class="field">Archivos del bot<input name="files" type="file" multiple required></label><small>Para bots completos, puedes subir un ZIP con los archivos del proyecto.</small><button class="button" type="submit">Subir al servidor</button><progress data-service-upload-progress="${service.id}" max="100" value="0" hidden></progress><pre class="service-output" data-service-upload-result="${service.id}"></pre></form><h4>Archivos</h4><div class="service-file-tools"><label class="field">Directorio<input data-service-directory="${service.id}" value="/"></label><button class="quiet-button" data-service-list-files="${service.id}">Listar archivos</button><pre class="service-output" data-service-files="${service.id}"></pre><label class="field">Ruta del archivo<input data-service-file="${service.id}" placeholder="server.properties"></label><button class="quiet-button" data-service-load-file="${service.id}">Abrir archivo</button><textarea data-service-file-content="${service.id}" rows="10" spellcheck="false" placeholder="Contenido del archivo"></textarea><button class="button" data-service-save-file="${service.id}">Guardar archivo</button></div><h4>Variable de inicio</h4><div class="service-file-tools"><label class="field">Clave<input data-service-variable-key="${service.id}" placeholder="Ej. SERVER_JARFILE"></label><label class="field">Valor<input data-service-variable-value="${service.id}" maxlength="4096"></label><button class="quiet-button" data-service-update-variable="${service.id}">Actualizar variable</button></div><h4>Backups</h4><div class="service-backup-actions"><button class="quiet-button" data-service-list-backups="${service.id}">Ver backups</button><button class="quiet-button" data-service-create-backup="${service.id}">Crear backup</button></div><pre class="service-output" data-service-backups="${service.id}"></pre></div></details>` : "";
    const canManage = service.status === "ready" && state.settings.client_management_enabled;
    return `<article class="contract-card service-card"><div><h3>${escapeHtml(service.name)} · ${service.runtime === "node" ? "Node.js 22" : "Python 3.12"}</h3><p>${service.memory_limit_mib} MiB RAM · ${service.disk_limit_gib} GiB disco · ${service.backup_slots} backups</p><p class="service-state-line">Estado: <strong>${escapeHtml(service.status)}</strong>${service.provisioning_error ? ` · ${escapeHtml(service.provisioning_error)}` : ""}</p>${canManage ? `<button class="button" data-open-service="${service.id}">Administrar servicio →</button>` : service.status === "provisioning_failed" ? `<button class="quiet-button" data-retry-service="${service.id}">Reintentar provisión</button>` : service.status === "ready" ? `<p class="small-muted">La administración integrada no está configurada.</p>` : `<p class="small-muted">Las herramientas estarán disponibles al terminar el aprovisionamiento.</p>`}${service.pterodactyl_url ? `<a class="button service-open-link" href="${escapeHtml(service.pterodactyl_url)}" target="_blank" rel="noopener noreferrer">Abrir Panel Pterodactyl ↗</a>` : ""}<button class="danger-button service-delete-button" data-delete-service="${service.id}">Eliminar servicio</button></div><span class="state ${service.status === "ready" ? "active" : service.status === "provisioning_failed" ? "expired" : "pending"}">${escapeHtml(service.status)}</span></article>`;
  }).join("") : hasProvisionableContract
    ? state.settings.provisioning_enabled
      ? `<div class="empty-card"><h3>Tienes una plaza disponible</h3><p>Aún no hay un servidor creado para esta plaza. Ve a <strong>Contratos y pagos</strong> y selecciona “Crear servicio”. Después aparecerá aquí para subir los archivos del bot.</p><button class="quiet-button" data-customer-tab="contracts">Ir a contratos y pagos</button></div>`
      : `<div class="empty-card"><h3>Tu contrato está activo, pero falta crear el servidor</h3><p>La conexión de aprovisionamiento aún no está configurada. La carga de archivos aparecerá cuando administración habilite la Application API de Pterodactyl y cree el servidor de tu plaza.</p><button class="quiet-button" data-customer-tab="contracts">Ver mi contrato</button></div>`
    : `<div class="empty-card"><h3>Aún no tienes un servidor para administrar</h3><p>Solicita un plan y espera a que se confirme el pago. Después podrás crear un servidor en una plaza activa.</p><button class="quiet-button" data-customer-tab="catalog">Ver planes disponibles</button></div>`;
  const activeContracts = state.contracts.filter((contract) => contract.status === "active");
  const summary = `<section id="overview" class="customer-summary"><article><span>CONTRATOS ACTIVOS</span><strong>${activeContracts.length}</strong><small>Ciclos vigentes</small></article><article><span>PLAZAS DISPONIBLES</span><strong>${activeContracts.reduce((sum, contract) => sum + contract.available_services, 0)}</strong><small>Para nuevos servicios</small></article><article><span>SERVICIOS ALOJADOS</span><strong>${state.services.length}</strong><small>En ByteIN Hosting</small></article><article><span>PAGOS PENDIENTES</span><strong>${state.contracts.filter((contract) => contract.payment_status === "pending").length}</strong><small>En revisión manual</small></article></section>`;
  const customerViews = {
    overview: summary,
    catalog: `<section><div class="section-head"><div><div class="eyebrow">OFERTAS ACTIVAS</div><h2>Planes disponibles</h2><p>El ciclo y sus recursos quedan registrados en tu contrato.</p></div></div><div class="grid">${planCards}</div><div class="payment-note"><strong>Pago manual</strong><br>${paymentInstructions}</div></section>`,
    contracts: `<section><div class="section-head"><div><div class="eyebrow">TU CUENTA</div><h2>Contratos y pagos</h2><p>Cada compra conserva sus propios recursos, precio y periodo.</p></div></div><div class="contract-list">${contracts}</div></section>`,
    services: `<section><div class="section-head"><div><div class="eyebrow">TUS SERVICIOS</div><h2>Servidores alojados</h2><p>Selecciona un servicio para administrar sus archivos, consola y configuración.</p></div></div><div class="contract-list">${services}</div></section>`,
    support: `<section><div class="section-head"><div><div class="eyebrow">CENTRO DE AYUDA</div><h2>Soporte</h2><p>Crea una solicitud y sigue las respuestas del equipo.</p></div></div><div class="support-layout"><section class="panel"><h3>Nueva solicitud</h3><form id="support-create-form"><label class="field">Asunto<input name="subject" required minlength="3" maxlength="120"></label><label class="field">Mensaje<textarea name="body" required maxlength="8000" rows="4"></textarea></label><button class="button" type="submit">Enviar ticket</button></form></section><section class="panel"><h3>Mis tickets</h3>${renderTicketCards(false)}</section></div></section>`,
    security: renderSecuritySection(),
  };
  const selectedView = customerViews[state.customerTab] ?? summary;
  return `${renderHeader()}<div class="notice hidden" data-notice></div><div class="error hidden" data-error role="alert"></div>${selectedView}<footer class="portal-footer">BYTEIN HOSTING <b>·</b> TU SERVICIO, TU CICLO</footer></main></div>`;
}

function renderAdmin() {
  const planRows = state.plans.length ? state.plans.map((plan) => `<div class="plan-admin-row"><div><strong>${escapeHtml(plan.name)} · ${money(plan.monthly_price_cents, plan.currency)}/mes</strong><small>${plan.service_slots} servicio(s) · ${plan.memory_limit_mib} MiB RAM · ${plan.disk_limit_gib} GiB · ${plan.cpu_limit_percent ?? 100}% CPU · ${plan.duration_months} mes(es) · ${plan.is_active ? "Publicado" : "Pausado"}</small>${renderPlanEditForm(plan)}</div><button class="quiet-button" data-toggle-plan="${plan.id}" data-active="${plan.is_active}">${plan.is_active ? "Pausar" : "Publicar"}</button></div>`).join("") : `<div class="empty-card">Crea el primer plan para que aparezca en el catálogo.</div>`;
  const contracts = state.contracts.length ? state.contracts.map((contract) => {
    const capacity = contract.service_slots + contract.extra_service_slots;
    return `<article class="contract-admin-row"><div><strong>${escapeHtml(contract.user_email)} · ${escapeHtml(contract.plan_name)}</strong><p>${money(contract.amount_cents, contract.currency)} · ${contract.duration_months} mes(es) · ${contract.used_services}/${capacity} servicio(s) · ${statusName(contract.status)} · pago ${contract.payment_status === "paid" ? "confirmado" : "pendiente"}</p><p>${contract.starts_at ? `Inicio ${date(contract.starts_at)} · vence ${date(contract.expires_at)}` : `Solicitado ${date(contract.created_at)}`}</p>${["active", "suspended"].includes(contract.status) ? `<form class="contract-capacity-form" data-contract-capacity="${contract.id}"><label class="field">Plazas extra<input name="extra_service_slots" type="number" min="0" max="100" value="${contract.extra_service_slots}"></label><button class="quiet-button" type="submit">Guardar capacidad</button></form>` : ""}</div><div class="contract-admin-actions">${contract.status === "pending" ? `<button class="button" data-contract-status="active" data-contract-id="${contract.id}">Confirmar pago y activar</button><button class="danger-button" data-contract-status="cancelled" data-contract-id="${contract.id}">Rechazar</button>` : contract.status === "active" ? `<button class="quiet-button" data-contract-status="suspended" data-contract-id="${contract.id}">Suspender</button><button class="danger-button" data-contract-status="cancelled" data-contract-id="${contract.id}">Cancelar</button>` : contract.status === "suspended" ? `<button class="button" data-contract-status="active" data-contract-id="${contract.id}">Reactivar</button><button class="danger-button" data-contract-status="cancelled" data-contract-id="${contract.id}">Cancelar</button>` : ""}</div></article>`;
  }).join("") : `<div class="empty-card">Aún no hay solicitudes de contrato.</div>`;
  const serviceRows = state.services.length ? state.services.map((service) => `<article class="contract-admin-row"><div><strong>${escapeHtml(service.user_email)} · ${escapeHtml(service.name)}</strong><p>${service.runtime === "node" ? "Node.js 22" : "Python 3.12"} · ${service.memory_limit_mib} MiB RAM · ${service.disk_limit_gib} GiB disco · ${escapeHtml(service.status)}</p>${service.provisioning_error ? `<p>${escapeHtml(service.provisioning_error)}</p>` : ""}</div><div class="contract-admin-actions">${service.pterodactyl_url ? `<a class="button service-open-link" href="${escapeHtml(service.pterodactyl_url)}" target="_blank" rel="noopener noreferrer">Abrir Pterodactyl ↗</a>` : service.status === "provisioning_failed" ? `<button class="quiet-button" data-retry-service="${service.id}">Reintentar</button>` : ""}<button class="danger-button" data-delete-service="${service.id}">Eliminar</button></div></article>`).join("") : `<div class="empty-card">Todavía no se han aprovisionado servicios.</div>`;
  const proofRows = state.proofs.length ? state.proofs.map((proof) => `<article class="contract-admin-row"><div><strong>${escapeHtml(proof.user_email)} · ${escapeHtml(proof.plan_name)}</strong><p>${escapeHtml(proof.original_name)} · ${(proof.size_bytes / 1024).toFixed(0)} KiB · ${proofStatusName(proof.status)}</p><p>Contrato ${proof.contract_id.slice(0, 8)} · subido ${new Date(proof.created_at).toLocaleString("es")}${proof.review_note ? ` · ${escapeHtml(proof.review_note)}` : ""}</p></div><div class="contract-admin-actions"><a class="quiet-button" href="/api/payment-proofs/${proof.id}/download" target="_blank" rel="noopener noreferrer">Ver comprobante ↗</a>${proof.status === "pending" ? `<button class="button" data-proof-review="accepted" data-proof-id="${proof.id}">Marcar válido</button><button class="danger-button" data-proof-review="rejected" data-proof-id="${proof.id}">Rechazar</button>` : ""}</div></article>`).join("") : `<div class="empty-card">No hay comprobantes enviados.</div>`;
  const userRows = state.users.length ? state.users.map((user) => `<article class="contract-admin-row user-admin-row"><div><strong>${escapeHtml(user.display_name)} · ${escapeHtml(user.email)}</strong><p>${user.role} · ${user.email_verified ? "correo verificado" : "correo sin verificar"} · ${user.contract_count} contratos · ${user.service_count} servicios · ${user.is_active ? "activa" : "desactivada"}</p></div><div class="contract-admin-actions"><select data-user-role="${user.id}"><option value="customer" ${user.role === "customer" ? "selected" : ""}>Cliente</option><option value="support" ${user.role === "support" ? "selected" : ""}>Soporte</option><option value="admin" ${user.role === "admin" ? "selected" : ""}>Administrador</option></select><button class="quiet-button" data-save-user-role="${user.id}" data-current-role="${user.role}">Guardar rol</button><button class="${user.is_active ? "danger-button" : "quiet-button"}" data-user-active="${user.id}" data-active="${user.is_active}">${user.is_active ? "Desactivar" : "Reactivar"}</button></div></article>`).join("") : `<div class="empty-card">Todavía no hay cuentas de clientes o equipo.</div>`;
  const activeContracts = state.contracts.filter((contract) => contract.status === "active").length;
  const pendingContracts = state.contracts.filter((contract) => contract.status === "pending");
  const openTickets = state.tickets.filter((ticket) => ticket.status === "open" || ticket.status === "waiting_support").length;
  const overview = `<section class="admin-metrics"><article><span>CLIENTES</span><strong>${state.users.filter((user) => user.role === "customer").length}</strong><small>Cuentas registradas</small></article><article><span>CONTRATOS ACTIVOS</span><strong>${activeContracts}</strong><small>Ciclos vigentes</small></article><article><span>PAGOS PENDIENTES</span><strong>${pendingContracts.length}</strong><small>Esperando revisión</small></article><article><span>SERVICIOS</span><strong>${state.services.length}</strong><small>Alojados en Pterodactyl</small></article><article><span>TICKETS ABIERTOS</span><strong>${openTickets}</strong><small>Esperando soporte</small></article></section><section class="panel overview-queue"><div class="section-head"><div><div class="eyebrow">PENDIENTES</div><h2>Solicitudes recientes</h2><p>Revisa los pagos antes de activar el contrato.</p></div><button class="quiet-button" data-admin-tab="contracts">Ver todas</button></div>${pendingContracts.length ? pendingContracts.slice(0,5).map((contract) => `<article class="contract-admin-row"><div><strong>${escapeHtml(contract.user_email)} · ${escapeHtml(contract.plan_name)}</strong><p>${money(contract.amount_cents, contract.currency)} · ${contract.duration_months} mes(es)</p></div><button class="button" data-admin-tab="contracts">Abrir solicitudes</button></article>`).join("") : `<div class="empty-card">No hay solicitudes pendientes.</div>`}</section>`;
  const content = state.adminTab === "overview"
    ? overview
    : state.adminTab === "plans"
    ? `<div class="admin-grid"><section class="panel"><h3>Crear oferta</h3><form id="plan-form"><label class="field">Nombre<input name="name" required minlength="2" maxlength="80"></label><label class="field">Descripción<textarea name="description" maxlength="500" rows="3"></textarea></label><label class="field">Servicios incluidos<input name="service_slots" type="number" min="1" max="100" value="1" required></label><label class="field">RAM por servicio · MiB<input name="memory_limit_mib" type="number" min="128" value="512" required></label><label class="field">Disco por servicio · GiB<input name="disk_limit_gib" type="number" min="1" value="2" required></label><label class="field">Backups por servicio<input name="backup_slots" type="number" min="0" value="1" required></label><label class="field">CPU por servicio · %<input name="cpu_limit_percent" type="number" min="1" max="6400" value="100" required></label><label class="field">Precio mensual · centavos<input name="monthly_price_cents" type="number" min="0" value="500" required></label><label class="field">Moneda<input name="currency" minlength="3" maxlength="3" value="USD" required></label><label class="field">Duración · meses<input name="duration_months" type="number" min="1" max="24" value="1" required></label><button class="button wide" type="submit">Publicar plan</button></form></section><section class="panel"><h3>Ofertas actuales</h3><div class="plan-admin-list">${planRows}</div></section></div>`
    : state.adminTab === "services"
      ? `<section class="panel"><div class="section-head"><div><div class="eyebrow">NODOS BYTEIN</div><h2>Servicios alojados</h2><p>Estado de provisión y enlaces al Panel de servidores.</p></div></div><div class="contract-admin-list">${serviceRows}</div></section>`
    : state.adminTab === "proofs"
        ? `<section class="panel"><div class="section-head"><div><div class="eyebrow">PAGOS MANUALES</div><h2>Comprobantes enviados</h2><p>Revisa el archivo y luego confirma el contrato desde la sección de pagos.</p></div></div><div class="contract-admin-list">${proofRows}</div></section>`
      : state.adminTab === "users"
        ? `<div class="admin-grid"><section class="panel"><h3>Invitar equipo</h3><form id="staff-invite-form"><label class="field">Nombre<input name="display_name" required minlength="2" maxlength="80"></label><label class="field">Correo<input name="email" type="email" required maxlength="320"></label><label class="field">Rol<select name="role"><option value="support">Soporte</option><option value="admin">Administrador</option></select></label><button class="button wide" type="submit">Enviar invitación</button></form><p class="small-muted">La persona recibirá un enlace para verificar el correo y definir su contraseña.</p></section><section class="panel"><div class="section-head"><div><div class="eyebrow">CUENTAS Y ACCESOS</div><h2>Clientes y equipo</h2><p>Desactivar una cuenta suspende sus servicios; al reactivarla se restauran los contratos activos.</p></div></div><div class="contract-admin-list">${userRows}</div></section></div>`
      : state.adminTab === "support"
        ? `<section class="panel"><div class="section-head"><div><div class="eyebrow">BUZÓN DE SOPORTE</div><h2>Tickets</h2><p>Responde, asigna y actualiza las solicitudes de los clientes.</p></div></div>${renderTicketCards(true)}</section>`
      : state.adminTab === "security"
        ? renderSecuritySection()
      : state.adminTab === "audit"
      ? `<section class="panel"><h3>Actividad reciente</h3><div class="contract-admin-list">${state.audit.length ? state.audit.map((event) => `<div class="contract-admin-row"><div><strong>${escapeHtml(event.action)}</strong><p>Registro ${escapeHtml(event.target_id)} · ${new Date(event.created_at).toLocaleString("es")}</p><p>${escapeHtml(JSON.stringify(event.details))}</p></div></div>`).join("") : `<div class="empty-card">Todavía no hay actividad registrada.</div>`}</div></section>`
      : `<section class="panel"><div class="section-head"><div><div class="eyebrow">REVISIONES</div><h2>Solicitudes de contrato</h2><p>Confirma manualmente los pagos antes de activar cada ciclo.</p></div></div><div class="contract-admin-list">${contracts}</div></section>`;
  return `${renderHeader()}<div class="notice hidden" data-notice></div><div class="error hidden" data-error role="alert"></div><nav class="section-nav">${["contracts", "proofs", "services", "users", "plans", "support", "audit"].map((tab) => `<button data-admin-tab="${tab}" class="${state.adminTab === tab ? "active" : ""}">${{ contracts: "Contratos y pagos", proofs: "Comprobantes", services: "Servicios alojados", users: "Clientes y cuentas", plans: "Planes", support: "Soporte", audit: "Auditoría" }[tab]}</button>`).join("")}</nav>${content}<footer class="portal-footer">BYTEIN HOSTING <b>·</b> ADMINISTRACIÓN COMERCIAL</footer></main></div>`;
}

async function loadData() {
  state.settings = await api("/api/settings");
  if (state.user.role === "admin") {
    [state.plans, state.contracts, state.services, state.proofs, state.users, state.tickets, state.audit] = await Promise.all([api("/api/admin/plans"), api("/api/admin/contracts"), api("/api/admin/services"), api("/api/admin/payment-proofs"), api("/api/admin/users"), api("/api/support/tickets"), api("/api/admin/audit")]);
  } else if (state.user.role === "support") {
    state.tickets = await api("/api/support/tickets");
  } else {
    [state.plans, state.contracts, state.services, state.tickets] = await Promise.all([api("/api/plans"), api("/api/contracts"), api("/api/services"), api("/api/support/tickets")]);
  }
}

async function renderPortal() {
  try {
    await loadData();
    app.innerHTML = state.user.role === "admin" ? renderAdmin() : state.user.role === "support" ? renderSupportPortal() : renderCustomer();
    bindPortalEvents();
  } catch (error) {
    if (error.message.includes("sesión") || error.message.includes("Inicia sesión")) { state.user = null; renderAuth(); return; }
    app.innerHTML = `${renderHeader()}<div class="error" role="alert">${escapeHtml(error.message)}</div><button class="quiet-button" id="retry">Reintentar</button></main></div>`;
    app.querySelector("#retry").addEventListener("click", () => void renderPortal());
  }
}

function bindPortalEvents() {
  app.querySelector("#logout")?.addEventListener("click", async () => {
    try { await api("/api/auth/logout", { method: "POST" }); }
    catch (error) { showMessage("[data-error]", error.message); }
    finally { state.user = null; state.authMode = "login"; renderAuth(); }
  });
  app.querySelectorAll("[data-open-service]").forEach((button) => button.addEventListener("click", async () => {
    state.selectedServiceId = button.dataset.openService;
    state.serviceTab = "overview";
    await renderPortal();
  }));
  app.querySelector("[data-back-to-services]")?.addEventListener("click", async () => {
    state.selectedServiceId = null;
    await renderPortal();
  });
  app.querySelectorAll("[data-service-tab]").forEach((button) => button.addEventListener("click", async () => {
    state.serviceTab = button.dataset.serviceTab;
    await renderPortal();
  }));
  app.querySelectorAll("[data-customer-tab]").forEach((button) => button.addEventListener("click", async () => {
    state.customerTab = button.dataset.customerTab;
    state.selectedServiceId = null;
    await renderPortal();
  }));
  app.querySelectorAll("[data-request-plan]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try { await api("/api/contracts", { method: "POST", body: JSON.stringify({ plan_id: button.dataset.requestPlan }) }); await renderPortal(); showMessage("[data-notice]", "Solicitud registrada. El contrato se activará cuando el pago sea confirmado."); }
    catch (error) { showMessage("[data-error]", error.message); button.disabled = false; }
  }));
  app.querySelectorAll("[data-proof-form]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button[type=submit]");
    submit.disabled = true;
    const file = new FormData(form).get("file");
    if (!file || file.size > 5 * 1024 * 1024) { showMessage("[data-error]", "El comprobante debe pesar como máximo 5 MiB."); submit.disabled = false; return; }
    try { await api(`/api/contracts/${form.dataset.contractId}/proof`, { method: "POST", body: new FormData(form) }); await renderPortal(); showMessage("[data-notice]", "Comprobante enviado para revisión."); }
    catch (error) { showMessage("[data-error]", error.message); submit.disabled = false; }
  }));
  app.querySelectorAll("[data-service-form]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button[type=submit]");
    submit.disabled = true;
    const values = Object.fromEntries(new FormData(form).entries());
    values.contract_id = form.dataset.contractId;
    try { await api("/api/services", { method: "POST", body: JSON.stringify(values) }); await renderPortal(); showMessage("[data-notice]", "Servicio aprovisionado en el Panel de ByteIN Hosting."); }
    catch (error) { showMessage("[data-error]", error.message); submit.disabled = false; }
  }));
  app.querySelectorAll("[data-service-refresh]").forEach((button) => button.addEventListener("click", async () => {
    try { const data = await api(`/api/services/${button.dataset.serviceRefresh}/control`); app.querySelector(`[data-service-status="${button.dataset.serviceRefresh}"]`).textContent = JSON.stringify(data, null, 2); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-service-console-connect]").forEach((button) => button.addEventListener("click", async () => {
    const id = button.dataset.serviceConsoleConnect;
    try {
      const payload = await api(`/api/services/${id}/websocket`);
      const connection = payload.data ?? payload;
      if (!connection.socket || !connection.token) throw new Error("Pterodactyl no devolvió una conexión de consola.");
      state.serviceSockets[id]?.close();
      const socket = new WebSocket(connection.socket);
      state.serviceSockets[id] = socket;
      const output = app.querySelector(`[data-service-console="${id}"]`);
      output.textContent = "Conectando consola…";
      socket.addEventListener("open", () => socket.send(JSON.stringify({ event: "auth", args: [connection.token] })));
      socket.addEventListener("message", (event) => {
        try {
          const message = JSON.parse(event.data);
          const lines = message.event === "console output" ? message.args?.[0] : message.event === "status" ? `Estado: ${message.args?.[0]}` : message.event === "token expiring" ? "La sesión de consola va a caducar; vuelve a conectar." : null;
          if (lines) output.textContent = `${output.textContent}\n${lines}`.slice(-30000);
        } catch { /* Ignore non-JSON websocket messages. */ }
      });
      socket.addEventListener("close", () => { output.textContent += "\nConsola desconectada."; });
      socket.addEventListener("error", () => { output.textContent += "\nError conectando con Wings."; });
    } catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-service-console-form]").forEach((form) => form.addEventListener("submit", (event) => {
    event.preventDefault();
    const id = form.dataset.serviceConsoleForm;
    const socket = state.serviceSockets[id];
    const input = form.querySelector("input[name=command]");
    if (!socket || socket.readyState !== WebSocket.OPEN) return showMessage("[data-error]", "Conecta la consola antes de enviar comandos.");
    socket.send(JSON.stringify({ event: "send command", args: [input.value] }));
    input.value = "";
  }));
  app.querySelectorAll("[data-service-power]").forEach((button) => button.addEventListener("click", async () => {
    const verb = { start: "iniciar", restart: "reiniciar", stop: "detener", kill: "forzar el apagado" }[button.dataset.signal];
    if (button.dataset.signal !== "start" && !window.confirm(`¿Quieres ${verb} este servidor?`)) return;
    button.disabled = true;
    try { await api(`/api/services/${button.dataset.servicePower}/power`, { method: "POST", body: JSON.stringify({ signal: button.dataset.signal }) }); showMessage("[data-notice]", `Se solicitó ${verb} el servidor.`); }
    catch (error) { showMessage("[data-error]", error.message); }
    finally { button.disabled = false; }
  }));
  app.querySelectorAll("[data-service-list-files]").forEach((button) => button.addEventListener("click", async () => {
    const id = button.dataset.serviceListFiles;
    const directory = app.querySelector(`[data-service-directory="${id}"]`).value || "/";
    try {
      const result = await api(`/api/services/${id}/files?directory=${encodeURIComponent(directory)}`);
      const browser = app.querySelector(`[data-service-files="${id}"]`);
      browser.replaceChildren();
      const entries = result.data ?? [];
      if (!entries.length) { browser.textContent = "Directorio vacío."; return; }
      for (const entry of entries) {
        const attributes = entry.attributes ?? {};
        const item = document.createElement("button");
        item.type = "button";
        item.className = "service-file-entry";
        item.textContent = `${attributes.is_file ? "📄" : "📁"} ${attributes.name ?? "(sin nombre)"}`;
        item.addEventListener("click", () => {
          const name = String(attributes.name ?? "");
          if (!name) return;
          if (attributes.is_file) {
            const filePath = `${directory.replace(/\/$/, "")}/${name}`.replace(/^\/$/, "/");
            app.querySelector(`[data-service-file="${id}"]`).value = filePath;
            app.querySelector(`[data-service-load-file="${id}"]`).click();
          } else {
            const nextDirectory = name === ".." ? directory.replace(/\/$/, "").split("/").slice(0, -1).join("/") || "/" : `${directory.replace(/\/$/, "")}/${name}`.replace(/^\/$/, "/");
            app.querySelector(`[data-service-directory="${id}"]`).value = nextDirectory;
            button.click();
          }
        });
        browser.append(item);
      }
    }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-service-upload-form]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const serviceId = form.dataset.serviceUploadForm;
    const input = form.querySelector('input[name="files"]');
    const files = [...input.files];
    const submit = form.querySelector('button[type="submit"]');
    const progress = form.querySelector(`[data-service-upload-progress="${serviceId}"]`);
    const result = form.querySelector(`[data-service-upload-result="${serviceId}"]`);
    if (!files.length || files.length > 20) { result.textContent = "Selecciona entre 1 y 20 archivos."; return; }
    submit.disabled = true;
    progress.hidden = false;
    progress.removeAttribute("value");
    result.textContent = `Subiendo ${files.length} archivo(s)…`;
    try {
      const response = await api(`/api/services/${serviceId}/upload`, { method: "POST", body: new FormData(form) });
      progress.value = 100;
      result.textContent = `Carga completa en ${response.directory}:\n${response.uploaded.map((item) => `${item.filename} (${(item.size_bytes / 1024 / 1024).toFixed(2)} MiB)`).join("\n")}`;
      input.value = "";
      const archives = response.uploaded.filter((item) => /\.(zip|tar|gz|tgz)$/i.test(item.filename));
      if (archives.length && window.confirm(`Se subieron ${archives.length} archivo(s) comprimido(s). ¿Extraerlos en ${response.directory}?`)) {
        for (const archive of archives) await api(`/api/services/${serviceId}/extract`, { method: "POST", body: JSON.stringify({ root: response.directory, file: archive.filename }) });
        result.textContent += "\nArchivo(s) extraído(s) en el slot.";
      }
      app.querySelector(`[data-service-directory="${serviceId}"]`).value = response.directory;
      app.querySelector(`[data-service-list-files="${serviceId}"]`).click();
      showMessage("[data-notice]", "Los archivos se subieron al slot del servicio.");
    } catch (error) { progress.hidden = true; result.textContent = error.message; showMessage("[data-error]", error.message); }
    finally { submit.disabled = false; }
  }));
  app.querySelectorAll("[data-service-load-file]").forEach((button) => button.addEventListener("click", async () => {
    const id = button.dataset.serviceLoadFile;
    const file = app.querySelector(`[data-service-file="${id}"]`).value;
    if (!file) return showMessage("[data-error]", "Indica la ruta del archivo.");
    try { const result = await api(`/api/services/${id}/file?file=${encodeURIComponent(file)}`); app.querySelector(`[data-service-file-content="${id}"]`).value = result.content; }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-service-save-file]").forEach((button) => button.addEventListener("click", async () => {
    const id = button.dataset.serviceSaveFile;
    const file = app.querySelector(`[data-service-file="${id}"]`).value;
    const content = app.querySelector(`[data-service-file-content="${id}"]`).value;
    if (!file || !window.confirm(`¿Guardar los cambios en ${file}?`)) return;
    try { await api(`/api/services/${id}/file`, { method: "PUT", body: JSON.stringify({ file, content }) }); showMessage("[data-notice]", "Archivo guardado."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-service-list-backups], [data-service-create-backup]").forEach((button) => button.addEventListener("click", async () => {
    const id = button.dataset.serviceListBackups || button.dataset.serviceCreateBackup;
    try {
      if (button.dataset.serviceCreateBackup) await api(`/api/services/${id}/backups`, { method: "POST", body: "{}" });
      const result = await api(`/api/services/${id}/backups`);
      app.querySelector(`[data-service-backups="${id}"]`).textContent = JSON.stringify(result.data?.map((item) => item.attributes) ?? result, null, 2);
      if (button.dataset.serviceCreateBackup) showMessage("[data-notice]", "Backup solicitado.");
    } catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-service-update-variable]").forEach((button) => button.addEventListener("click", async () => {
    const id = button.dataset.serviceUpdateVariable;
    const key = app.querySelector(`[data-service-variable-key="${id}"]`).value.trim();
    const value = app.querySelector(`[data-service-variable-value="${id}"]`).value;
    if (!key) return showMessage("[data-error]", "Indica la clave de la variable.");
    try { await api(`/api/services/${id}/startup`, { method: "PATCH", body: JSON.stringify({ key, value }) }); showMessage("[data-notice]", "Variable de inicio actualizada."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-retry-service]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try { await api(`/api/services/${button.dataset.retryService}/retry`, { method: "POST" }); await renderPortal(); showMessage("[data-notice]", "Provisión completada."); }
    catch (error) { showMessage("[data-error]", error.message); button.disabled = false; }
  }));
  app.querySelectorAll("[data-delete-service]").forEach((button) => button.addEventListener("click", async () => {
    if (!window.confirm("La eliminación borra el servidor y sus archivos de Pterodactyl y libera la plaza del contrato. ¿Continuar?")) return;
    button.disabled = true;
    try { await api(`/api/services/${button.dataset.deleteService}`, { method: "DELETE" }); await renderPortal(); showMessage("[data-notice]", "Servicio eliminado y plaza liberada."); }
    catch (error) { showMessage("[data-error]", error.message); button.disabled = false; }
  }));
  app.querySelectorAll(".admin-sidebar [data-admin-tab], .admin-content [data-admin-tab]").forEach((button) => button.addEventListener("click", () => { state.adminTab = button.dataset.adminTab; void renderPortal(); }));
  app.querySelector("#plan-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget).entries());
    for (const field of ["service_slots", "memory_limit_mib", "disk_limit_gib", "backup_slots", "cpu_limit_percent", "monthly_price_cents", "duration_months"]) values[field] = Number(values[field]);
    values.currency = values.currency.toUpperCase();
    try { await api("/api/admin/plans", { method: "POST", body: JSON.stringify(values) }); await renderPortal(); showMessage("[data-notice]", "Plan publicado correctamente."); }
    catch (error) { showMessage("[data-error]", error.message); }
  });
  app.querySelectorAll("[data-edit-plan]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form).entries());
    for (const field of ["service_slots", "memory_limit_mib", "disk_limit_gib", "backup_slots", "cpu_limit_percent", "monthly_price_cents", "duration_months"]) values[field] = Number(values[field]);
    values.currency = values.currency.toUpperCase();
    try { await api(`/api/admin/plans/${form.dataset.editPlan}`, { method: "PATCH", body: JSON.stringify(values) }); await renderPortal(); showMessage("[data-notice]", "Plan actualizado; los contratos existentes conservan sus condiciones originales."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-contract-capacity]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const extra = Number(new FormData(form).get("extra_service_slots"));
    try { await api(`/api/admin/contracts/${form.dataset.contractCapacity}/capacity`, { method: "PATCH", body: JSON.stringify({ extra_service_slots: extra }) }); await renderPortal(); showMessage("[data-notice]", "Capacidad del contrato actualizada."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-toggle-plan]").forEach((button) => button.addEventListener("click", async () => {
    try { await api(`/api/admin/plans/${button.dataset.togglePlan}`, { method: "PATCH", body: JSON.stringify({ is_active: button.dataset.active !== "true" }) }); await renderPortal(); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-contract-status]").forEach((button) => button.addEventListener("click", async () => {
    const verb = button.dataset.contractStatus === "active" ? "confirmar el pago y activar" : button.dataset.contractStatus === "cancelled" ? "cancelar" : button.dataset.contractStatus === "suspended" ? "suspender" : "actualizar";
    if (!window.confirm(`¿Quieres ${verb} este contrato?`)) return;
    try { await api(`/api/admin/contracts/${button.dataset.contractId}`, { method: "PATCH", body: JSON.stringify({ status: button.dataset.contractStatus }) }); await renderPortal(); showMessage("[data-notice]", button.dataset.contractStatus === "active" ? "Pago confirmado y contrato activado." : "Estado del contrato actualizado."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-proof-review]").forEach((button) => button.addEventListener("click", async () => {
    const nextStatus = button.dataset.proofReview;
    const note = nextStatus === "rejected" ? window.prompt("Indica brevemente por qué se rechaza el comprobante:") : "";
    if (nextStatus === "rejected" && note === null) return;
    try {
      await api(`/api/admin/payment-proofs/${button.dataset.proofId}`, { method: "PATCH", body: JSON.stringify({ status: nextStatus, note: note ?? "" }) });
      await renderPortal();
      showMessage("[data-notice]", nextStatus === "accepted" ? "Comprobante validado. Confirma el contrato en Contratos y pagos para activarlo." : "Comprobante rechazado; el cliente podrá enviar otro.");
    } catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelector("#support-create-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget).entries());
    try { await api("/api/support/tickets", { method: "POST", body: JSON.stringify(values) }); await renderPortal(); showMessage("[data-notice]", "Ticket enviado al equipo de soporte."); }
    catch (error) { showMessage("[data-error]", error.message); }
  });
  app.querySelectorAll("[data-ticket-reply]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form).entries());
    try { await api(`/api/support/tickets/${form.dataset.ticketReply}/messages`, { method: "POST", body: JSON.stringify(values) }); await renderPortal(); showMessage("[data-notice]", "Respuesta enviada."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-ticket-status-form]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form).entries());
    try { await api(`/api/support/tickets/${form.dataset.ticketStatusForm}/status`, { method: "PATCH", body: JSON.stringify(values) }); await renderPortal(); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-ticket-assign-form]").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form).entries());
    values.assigned_to = values.assigned_to || null;
    try { await api(`/api/support/tickets/${form.dataset.ticketAssignForm}/assignment`, { method: "PATCH", body: JSON.stringify(values) }); await renderPortal(); showMessage("[data-notice]", "Asignación de soporte actualizada."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelector("#staff-invite-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget).entries());
    try { await api("/api/admin/staff", { method: "POST", body: JSON.stringify(values) }); await renderPortal(); showMessage("[data-notice]", "Invitación enviada por correo."); }
    catch (error) { showMessage("[data-error]", error.message); }
  });
  app.querySelectorAll("[data-user-active]").forEach((button) => button.addEventListener("click", async () => {
    const nextActive = button.dataset.active !== "true";
    if (!window.confirm(nextActive ? "¿Reactivar esta cuenta?" : "¿Desactivar esta cuenta y suspender sus servicios?")) return;
    try { await api(`/api/admin/users/${button.dataset.userActive}/active`, { method: "PATCH", body: JSON.stringify({ is_active: nextActive }) }); await renderPortal(); showMessage("[data-notice]", nextActive ? "Cuenta reactivada." : "Cuenta desactivada y servicios suspendidos."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelectorAll("[data-save-user-role]").forEach((button) => button.addEventListener("click", async () => {
    const select = app.querySelector(`[data-user-role="${button.dataset.saveUserRole}"]`);
    if (!select || select.value === button.dataset.currentRole) return;
    try { await api(`/api/admin/users/${button.dataset.saveUserRole}/role`, { method: "PATCH", body: JSON.stringify({ role: select.value }) }); await renderPortal(); showMessage("[data-notice]", "Rol de cuenta actualizado."); }
    catch (error) { showMessage("[data-error]", error.message); }
  }));
  app.querySelector("#password-change-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget).entries());
    if (values.new_password !== values.password_confirm) { showMessage("[data-error]", "Las contraseñas nuevas no coinciden."); return; }
    try {
      await api("/api/auth/password/change", { method: "POST", body: JSON.stringify({ current_password: values.current_password, new_password: values.new_password }) });
      await renderPortal();
      showMessage("[data-notice]", "Contraseña actualizada y sesiones renovadas.");
    } catch (error) { showMessage("[data-error]", error.message); }
  });
}

async function start() {
  const params = new URLSearchParams(window.location.hash.slice(1));
  const verifyToken = params.get("verify_token");
  if (verifyToken) {
    history.replaceState(null, "", "/");
    try {
      await api("/api/auth/verify", { method: "POST", body: JSON.stringify({ token: verifyToken }) });
      state.authNotice = "Correo verificado. Ya puedes iniciar sesión.";
    } catch (error) { state.authNotice = error.message; }
  }
  const resetToken = params.get("reset_token");
  if (resetToken) {
    state.resetToken = resetToken;
    state.authMode = "reset";
    history.replaceState(null, "", "/");
    renderAuth();
    return;
  }
  try { state.user = await api("/api/auth/me"); await renderPortal(); }
  catch { state.user = null; renderAuth(); }
}

void start();
