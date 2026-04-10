/* ====================================================================
   SRE Agent — Chat Interface Logic
   All API calls go to /api/* — nginx proxies them to sre-agent:8888
   ==================================================================== */

const API_BASE = '/api';

// ── DOM refs ─────────────────────────────────────────────────────────
const messagesEl        = document.getElementById('messages');
const formEl            = document.getElementById('chat-form');
const inputEl           = document.getElementById('user-input');
const sendBtn           = document.getElementById('send-btn');
const attachBtn         = document.getElementById('attach-btn');
const fileInputEl       = document.getElementById('file-input');
const attachmentPreviewEl = document.getElementById('attachment-preview');
const chatAreaEl        = document.getElementById('chat-area');
const dropOverlayEl     = document.getElementById('drop-overlay');
const typingEl          = document.getElementById('typing-indicator');
const incidentListEl    = document.getElementById('incident-list');
const agentStatusEl     = document.getElementById('agent-status');
const modelLabelEl      = document.getElementById('model-label');
const refreshIncBtn     = document.getElementById('refresh-incidents');
const clearChatBtn      = document.getElementById('clear-chat');
const sessionListEl     = document.getElementById('session-list');
const refreshSessionsBtn= document.getElementById('refresh-sessions');
const jiraTicketListEl  = document.getElementById('jira-ticket-list');
const refreshJiraBtn    = document.getElementById('refresh-jira-tickets');
const obsPanelEl        = document.getElementById('obs-panel');
const obsBtn            = document.getElementById('obs-btn');
const obsCloseBtn       = document.getElementById('obs-close');
const historyPanelEl    = document.getElementById('history-panel');
const obsTabBtns        = document.querySelectorAll('.obs-tab');
const evaluationPanelEl = document.getElementById('evaluation-panel');
const refreshEvalBtn    = document.getElementById('refresh-evaluation');
const hintsPreviewEl    = document.getElementById('hints-preview');
const editHintsBtn      = document.getElementById('edit-hints-btn');
const hintsModal        = document.getElementById('hints-modal');
const hintsEditor       = document.getElementById('hints-editor');
const hintsSaveBtn      = document.getElementById('hints-save-btn');
const hintsCancelBtn    = document.getElementById('hints-cancel-btn');
const hintsModalClose   = document.getElementById('hints-modal-close');
const learningsListEl   = document.getElementById('learnings-list');
const refreshLearningsBtn = document.getElementById('refresh-learnings');
const newChatBtn        = document.getElementById('new-chat-btn');
const sessionTitleEl    = document.getElementById('session-title');
const readonlyBanner    = document.getElementById('readonly-banner');
const resumeChatBtn     = document.getElementById('resume-chat-btn');
const ticketTraceDetailEl = document.getElementById('ticket-trace-detail');

// ── Session state ────────────────────────────────────────────────────
let currentSessionId  = null;   // UUID for the active live session
let viewingSessionId  = null;   // UUID of a historical session being viewed (read-only)
let isReadOnly        = false;
let pendingAttachments = [];    // Files selected in UI before sending
let ticketsLoadVersion = 0;

const MAX_ATTACHMENT_SIZE_BYTES = 10 * 1024 * 1024;
const MAX_ATTACHMENTS_PER_MESSAGE = 5;

function formatFileSize(size) {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function buildAttachmentKind(type) {
  if (type.startsWith('image/')) return 'image';
  if (type.startsWith('video/')) return 'video';
  if (type === 'application/pdf') return 'pdf';
  return 'file';
}

function renderAttachmentPreview() {
  attachmentPreviewEl.innerHTML = '';

  if (!pendingAttachments.length) {
    attachmentPreviewEl.classList.add('hidden');
    return;
  }

  attachmentPreviewEl.classList.remove('hidden');

  pendingAttachments.forEach(att => {
    const item = document.createElement('div');
    item.className = 'attachment-item';

    const icon = att.kind === 'image' ? '🖼' : att.kind === 'video' ? '🎬' : att.kind === 'pdf' ? '📄' : '📎';

    item.innerHTML = `
      <div class="attachment-meta">
        <span class="attachment-icon">${icon}</span>
        <span class="attachment-name" title="${escapeHtml(att.name)}">${escapeHtml(att.name)}</span>
        <span class="attachment-size">${formatFileSize(att.size)}</span>
      </div>
      <button type="button" class="attachment-remove" data-id="${att.id}" title="Remove">✕</button>
    `;

    item.querySelector('.attachment-remove').addEventListener('click', () => {
      pendingAttachments = pendingAttachments.filter(a => a.id !== att.id);
      renderAttachmentPreview();
    });

    attachmentPreviewEl.appendChild(item);
  });
}

function clearPendingAttachments() {
  pendingAttachments = [];
  fileInputEl.value = '';
  renderAttachmentPreview();
}

// ── Accept files from any source (picker, drag-drop, paste) ─────────
function acceptFiles(files) {
  if (isReadOnly) return;
  const accepted = [];

  for (const file of files) {
    if (pendingAttachments.length + accepted.length >= MAX_ATTACHMENTS_PER_MESSAGE) break;
    const kind = buildAttachmentKind(file.type || '');
    if (!['image', 'video', 'pdf'].includes(kind)) continue;
    if (file.size > MAX_ATTACHMENT_SIZE_BYTES) continue;
    accepted.push({
      id: generateUUID(),
      file,
      name: file.name,
      size: file.size,
      type: file.type,
      kind,
    });
  }

  if (!accepted.length) return;
  pendingAttachments = [...pendingAttachments, ...accepted];
  renderAttachmentPreview();
}

function getAttachmentTextSummary(attachments) {
  if (!attachments.length) return '';
  const lines = attachments.map(att => `- ${att.name} (${att.kind}, ${formatFileSize(att.size)})`);
  return `\n\nAttached files:\n${lines.join('\n')}`;
}

async function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error(`Failed reading ${file.name}`));
    reader.readAsDataURL(file);
  });
}

async function buildAttachmentPayload(items) {
  const payload = [];
  for (const item of items) {
    const dataUrl = await fileToDataUrl(item.file);
    const base64 = String(dataUrl).split(',')[1] || '';
    payload.push({
      name: item.name,
      mime_type: item.type,
      kind: item.kind,
      size_bytes: item.size,
      content_base64: base64,
    });
  }
  return payload;
}

function generateUUID() {
  return crypto.randomUUID ? crypto.randomUUID()
    : ([1e7]+-1e3+-4e3+-8e3+-1e11).replace(/[018]/g,
        c => (c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> c / 4).toString(16));
}

function startNewSession() {
  currentSessionId = generateUUID();
  viewingSessionId = null;
  isReadOnly       = false;
  readonlyBanner.classList.add('hidden');
  sessionTitleEl.textContent = 'New Conversation';
  clearMessages();
  clearPendingAttachments();
  markActiveSession(null);
  inputEl.focus();
}

// ── Simple markdown renderer (bold, code, bullets, line breaks) ──────
function renderMarkdown(text) {
  return text
    // ``` code blocks
    .replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) =>
      `<pre><code>${escapeHtml(code.trim())}</code></pre>`
    )
    // `inline code`
    .replace(/`([^`]+)`/g, (_, c) => `<code>${escapeHtml(c)}</code>`)
    // **bold**
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    // *italic*
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    // Bullet list lines starting with - or •
    .replace(/^[\-•]\s+(.+)$/gm, '<li>$1</li>')
    .replace(/(<li>.*<\/li>)/gs, '<ul>$1</ul>')
    // Double newline → paragraph break
    .replace(/\n{2,}/g, '</p><p>')
    // Single newline
    .replace(/\n/g, '<br>');
}

function escapeHtml(str) {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// ── Message rendering ───────────────────────────────────────────────
function appendMessage(role, text, toolCalls = [], attachments = [], pipelineData = {}) {
  const wrapper   = document.createElement('div');
  wrapper.className = `message ${role}`;

  const avatar = document.createElement('div');
  avatar.className = 'avatar';
  avatar.textContent = role === 'user' ? 'YOU' : 'SRE';

  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.innerHTML = `<p>${renderMarkdown(text)}</p>`;

  if (attachments.length > 0) {
    const attachmentsEl = document.createElement('div');
    attachmentsEl.className = 'message-attachments';

    attachments.forEach(att => {
      const chip = document.createElement('div');
      chip.className = 'message-attachment-chip';
      const icon = att.kind === 'image' ? '🖼' : att.kind === 'video' ? '🎬' : att.kind === 'pdf' ? '📄' : '📎';
      chip.innerHTML = `
        <span>${icon}</span>
        <span class="chip-name" title="${escapeHtml(att.name)}">${escapeHtml(att.name)}</span>
        <span class="chip-size">${formatFileSize(att.size)}</span>
      `;
      attachmentsEl.appendChild(chip);
    });

    bubble.appendChild(attachmentsEl);
  }

  // Tool calls disclosure
  if (toolCalls.length > 0) {
    const tc = document.createElement('div');
    tc.className = 'tool-calls';

    const toggle = document.createElement('button');
    toggle.className = 'tool-calls-toggle';
    toggle.textContent = `⚡ ${toolCalls.length} tool call${toolCalls.length > 1 ? 's' : ''}`;

    const tcBar = document.createElement('div');
    tcBar.className = 'tc-bar';
    tcBar.appendChild(toggle);

    const body = document.createElement('div');
    body.className = 'tool-calls-body';

    toolCalls.forEach(call => {
      const item = document.createElement('div');
      item.className = 'tool-call-item';
      item.innerHTML = `
        <div class="tc-header">${escapeHtml(call.tool)}</div>
        <div class="tc-body">${escapeHtml(JSON.stringify(call.input, null, 2))}</div>
        <div class="tc-output">${escapeHtml(call.output)}</div>
      `;
      body.appendChild(item);
    });

    toggle.addEventListener('click', () => body.classList.toggle('open'));
    tc.appendChild(tcBar);
    tc.appendChild(body);
    bubble.appendChild(tc);
  }

  wrapper.appendChild(avatar);
  wrapper.appendChild(bubble);

  // Always show "Create Jira Ticket" button on agent messages
  if (role === 'agent' && text && text.trim() && !isReadOnly) {
    const jiraBar = document.createElement('div');
    jiraBar.className = 'tc-bar jira-bar';
    const createJiraBtn = document.createElement('button');
    createJiraBtn.className = 'create-jira-btn';
    createJiraBtn.textContent = '🎫 Create Jira Ticket';
    createJiraBtn.addEventListener('click', () => createJiraFromMessage(text, createJiraBtn, pipelineData));
    jiraBar.appendChild(createJiraBtn);
    bubble.appendChild(jiraBar);
  }

  // Insert before typing indicator
  messagesEl.insertBefore(wrapper, typingEl);
  scrollToBottom();
  return wrapper;
}

function scrollToBottom() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function setTyping(visible, statusText = '') {
  typingEl.classList.toggle('hidden', !visible);
  const statusEl = typingEl.querySelector('.typing-status');
  const dotsEl   = typingEl.querySelector('.bubble.typing');
  if (visible && statusText) {
    if (statusEl) statusEl.textContent = statusText;
    if (dotsEl)   dotsEl.classList.add('has-status');
  } else {
    if (statusEl) statusEl.textContent = '';
    if (dotsEl)   dotsEl.classList.remove('has-status');
  }
  if (visible) scrollToBottom();
}

function setInputLocked(locked) {
  inputEl.disabled = locked;
  sendBtn.disabled = locked;
  attachBtn.disabled = locked;
}

// ── Health check ────────────────────────────────────────────────────
async function checkHealth() {
  try {
    const res  = await fetch(`${API_BASE}/health`);
    const data = await res.json();

    agentStatusEl.className = 'status-badge healthy';
    agentStatusEl.querySelector('.status-text').textContent = 'Agent healthy';

    // Strip model ID to a readable short name
    const model = (data.model || '')
      .replace('anthropic.', '')
      .replace('-v1:0', '')
      .replace(/-20\d{6}/, '');
    modelLabelEl.textContent = model || data.model || 'unknown';

    if (data.rag_enabled === false) {
      modelLabelEl.textContent += ' · RAG off';
    }
  } catch {
    agentStatusEl.className = 'status-badge error';
    agentStatusEl.querySelector('.status-text').textContent = 'Agent unreachable';
    modelLabelEl.textContent = '—';
  }
}

// ── Incident list ───────────────────────────────────────────────────
async function loadIncidents() {
  try {
    const res  = await fetch(`${API_BASE}/incidents`);
    const data = await res.json();

    const active = (data.incidents || []).filter(i => i.status !== 'resolved');
    incidentListEl.innerHTML = '';

    if (active.length === 0) {
      incidentListEl.innerHTML = '<li class="incident-empty">No active incidents ✓</li>';
      return;
    }

    active.forEach(inc => {
      const li = document.createElement('li');
      li.className = 'incident-item';
      const sevClass = (inc.severity || 'P4').replace(/[^P1-4]/g, '');
      li.innerHTML = `
        <span class="inc-sev ${inc.severity}">${escapeHtml(inc.severity)}</span>
        <div class="inc-body">
          <div class="inc-id">${escapeHtml(inc.id)}</div>
          <div class="inc-title">${escapeHtml(inc.title)}</div>
          <div class="inc-status">${escapeHtml(inc.status)}</div>
        </div>
      `;
      incidentListEl.appendChild(li);
    });
  } catch {
    incidentListEl.innerHTML = '<li class="incident-empty">Could not load incidents</li>';
  }
}

// ── Send message ────────────────────────────────────────────────────
async function sendMessage(text) {
  const trimmed = text.trim();
  if ((!trimmed && pendingAttachments.length === 0) || isReadOnly) return;

  const selectedAttachments = [...pendingAttachments];
  const messageToDisplay = trimmed || '(attachment message)';

  if (!currentSessionId) currentSessionId = generateUUID();

  appendMessage('user', messageToDisplay, [], selectedAttachments);
  inputEl.value = '';
  autoResize();
  setInputLocked(true);
  setTyping(true, 'Connecting…');

  try {
    const attachmentPayload = await buildAttachmentPayload(selectedAttachments);
    const payload = {
      message: trimmed,
      session_id: currentSessionId,
      attachments: attachmentPayload,
    };

    const res = await fetch(`${API_BASE}/chat/stream`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify(payload),
    });

    if (!res.ok) {
      const err = await res.text();
      throw new Error(`HTTP ${res.status}: ${err}`);
    }

    const reader  = res.body.getReader();
    const decoder = new TextDecoder();
    let   buffer  = '';
    let   data    = null;
    let   streamDone = false;

    while (!streamDone) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop(); // keep incomplete last line

      for (const line of lines) {
        if (!line.startsWith('data: ')) continue;
        const raw = line.slice(6).trim();
        if (raw === '[DONE]') { streamDone = true; break; }

        let evt;
        try { evt = JSON.parse(raw); } catch { continue; }

        if (evt.type === 'session') {
          currentSessionId = evt.session_id;
        } else if (evt.type === 'status') {
          setTyping(true, evt.message);
        } else if (evt.type === 'response') {
          data = evt;
        } else if (evt.type === 'error') {
          throw new Error(evt.message);
        }
      }
    }

    // Release the stream so the browser doesn't wait for more chunks
    reader.cancel().catch(() => {});

    setTyping(false);

    if (!data) throw new Error('No response received from agent.');

    appendMessage('agent', data.response || '(no response)', data.tool_calls || [], [], {
      ticket: data.ticket || {},
      jira_ticket_markdown: data.jira_ticket_markdown || '',
    });

    if (sessionTitleEl.textContent === 'New Conversation') {
      const titleSource = trimmed || selectedAttachments[0]?.name || 'New Conversation';
      sessionTitleEl.textContent = titleSource.length > 60
        ? titleSource.slice(0, 60) + '…' : titleSource;
    }

    loadIncidents();
    loadSessions();
    loadJiraTickets();
    renderEvaluation(data);
    loadLearnings();
    clearPendingAttachments();
  } catch (err) {
    setTyping(false);
    appendMessage('agent', `⚠️ Error communicating with the agent:\n\`${err.message}\`\n\nMake sure the \`sre-agent\` container is running.`);
  } finally {
    setInputLocked(false);
    inputEl.focus();
  }
}

// ── Auto-resize textarea ─────────────────────────────────────────────
function autoResize() {
  inputEl.style.height = 'auto';
  inputEl.style.height = `${Math.min(inputEl.scrollHeight, 160)}px`;
}

// ── Event listeners ──────────────────────────────────────────────────
formEl.addEventListener('submit', e => {
  e.preventDefault();
  sendMessage(inputEl.value);
});

inputEl.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendMessage(inputEl.value);
  }
});

inputEl.addEventListener('input', autoResize);

refreshIncBtn.addEventListener('click', loadIncidents);

clearChatBtn.addEventListener('click', clearMessages);

newChatBtn.addEventListener('click', startNewSession);

refreshSessionsBtn.addEventListener('click', loadSessions);
refreshJiraBtn.addEventListener('click', loadJiraTickets);

resumeChatBtn.addEventListener('click', () => {
  // Start a brand-new session pre-seeded with the first user message of the viewed session
  startNewSession();
});

document.querySelectorAll('.quick-btn').forEach(btn => {
  btn.addEventListener('click', () => sendMessage(btn.dataset.prompt));
});

attachBtn.addEventListener('click', () => {
  if (isReadOnly) return;
  fileInputEl.click();
});

fileInputEl.addEventListener('change', () => {
  acceptFiles(Array.from(fileInputEl.files || []));
  fileInputEl.value = ''; // reset so same file can be re-added after removal
});

// ── Paste images / files from clipboard into textarea ────────────────
inputEl.addEventListener('paste', e => {
  const items = Array.from(e.clipboardData?.items || []);
  const fileItems = items.filter(item => item.kind === 'file');
  if (!fileItems.length) return;
  const files = fileItems.map(item => item.getAsFile()).filter(Boolean);
  if (files.length) acceptFiles(files);
});

// ── Drag-and-drop onto the whole chat area ───────────────────────────
let _dragCounter = 0;

function _hasDragFiles(e) {
  return e.dataTransfer && Array.from(e.dataTransfer.types).includes('Files');
}

chatAreaEl.addEventListener('dragenter', e => {
  e.preventDefault();
  if (!_hasDragFiles(e) || isReadOnly) return;
  _dragCounter++;
  if (_dragCounter === 1) dropOverlayEl.classList.remove('hidden');
});

chatAreaEl.addEventListener('dragleave', () => {
  _dragCounter = Math.max(0, _dragCounter - 1);
  if (_dragCounter === 0) dropOverlayEl.classList.add('hidden');
});

chatAreaEl.addEventListener('dragover', e => {
  e.preventDefault();
  if (_hasDragFiles(e)) e.dataTransfer.dropEffect = 'copy';
});

chatAreaEl.addEventListener('drop', e => {
  e.preventDefault();
  _dragCounter = 0;
  dropOverlayEl.classList.add('hidden');
  if (isReadOnly) return;
  const files = Array.from(e.dataTransfer?.files || []);
  acceptFiles(files);
});

// ── Sessions panel ───────────────────────────────────────────────────
function formatRelativeDate(iso) {
  const d    = new Date(iso);
  const now  = new Date();
  const diffMs = now - d;
  const mins = Math.floor(diffMs / 60000);
  if (mins < 1)   return 'just now';
  if (mins < 60)  return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24)   return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  if (days < 7)   return `${days}d ago`;
  return d.toLocaleDateString();
}

function markActiveSession(sessionId) {
  document.querySelectorAll('.session-item').forEach(el => {
    el.classList.toggle('active', el.dataset.sessionId === sessionId);
  });
}

function severityClass(value) {
  const sev = String(value || 'N/A').toUpperCase();
  if (sev === 'P1') return 'p1';
  if (sev === 'P2') return 'p2';
  if (sev === 'P3') return 'p3';
  if (sev === 'P4') return 'p4';
  return 'na';
}

// Keys we've already fired a "resolved" notification for (survives re-renders)
const _notifiedResolved = new Set();

// Request browser notification permission once on load
if ('Notification' in window && Notification.permission === 'default') {
  Notification.requestPermission();
}

async function loadJiraTickets() {
  const loadId = ++ticketsLoadVersion;

  try {
    // Fetch sessions + status cache + existing feedback in parallel
    const [sessionsRes, statusRes, feedbackRes] = await Promise.all([
      fetch(`${API_BASE}/sessions`),
      fetch(`${API_BASE}/jira/tickets/status`).catch(() => null),
      fetch(`${API_BASE}/tickets/feedback`).catch(() => null),
    ]);
    if (!sessionsRes.ok) throw new Error(`HTTP ${sessionsRes.status}`);

    const sessions = await sessionsRes.json();
    const statusCache = statusRes?.ok ? (await statusRes.json()).statuses || {} : {};
    const feedbackAll = feedbackRes?.ok ? (await feedbackRes.json()).feedback || [] : [];
    // Build a map: ticket_key → latest feedback
    const feedbackMap = {};
    feedbackAll.forEach(fb => { if (fb.ticket_key) feedbackMap[fb.ticket_key] = fb; });
    const recentSessions = Array.isArray(sessions) ? sessions.slice(0, 20) : [];

    if (!recentSessions.length) {
      jiraTicketListEl.innerHTML = '<div class="session-empty">No Jira tickets yet</div>';
      return;
    }

    const traces = await Promise.all(recentSessions.map(async session => {
      try {
        const res = await fetch(`${API_BASE}/sessions/${session.id}/trace`);
        if (!res.ok) return { session, events: [] };
        const data = await res.json();
        return { session, events: Array.isArray(data.events) ? data.events : [] };
      } catch {
        return { session, events: [] };
      }
    }));

    // Prevent stale paint if a newer load starts while this one is in-flight.
    if (loadId !== ticketsLoadVersion) return;

    const tickets = [];
    traces.forEach(({ session, events }) => {
      if (!events.length) return;

      events.forEach((event, idx) => {
        if (event.stage !== 'jira_issue') return;
        let jira = event.payload || {};
        if (typeof jira === 'string') try { jira = JSON.parse(jira); } catch { return; }
        if (jira.status !== 'created' || !jira.key) return;

        const prior = events.slice(0, idx + 1).reverse();
        const ticketEvent = prior.find(e => e.stage === 'ticket' && e.payload);
        let ticket = ticketEvent?.payload || {};
        if (typeof ticket === 'string') try { ticket = JSON.parse(ticket); } catch { ticket = {}; }

        const statusInfo = statusCache[jira.key] || null;

        tickets.push({
          key: jira.key,
          url: jira.url || '',
          createdAt: event.created_at || session.updated_at,
          sessionId: session.id,
          sessionTitle: session.title || 'Conversation',
          title: ticket.title || session.title || jira.key,
          severity: ticket.severity || 'N/A',
          jiraStatus: statusInfo?.status || null,
          resolved: statusInfo?.resolved || false,
          traceEvents: events,
          feedback: feedbackMap[jira.key] || null,
        });
      });
    });

    tickets.sort((a, b) => new Date(b.createdAt) - new Date(a.createdAt));

    // Fire browser notification for newly resolved tickets
    tickets.forEach(ticket => {
      if (ticket.resolved && !_notifiedResolved.has(ticket.key)) {
        _notifiedResolved.add(ticket.key);
        _notifyResolved(ticket);
      }
    });

    jiraTicketListEl.innerHTML = '';
    if (!tickets.length) {
      jiraTicketListEl.innerHTML = '<div class="session-empty">No Jira tickets yet</div>';
      return;
    }

    tickets.forEach(ticket => {
      const item = document.createElement('div');
      item.className = `jira-ticket-item${ticket.resolved ? ' resolved' : ''}`;

      const safeKey = escapeHtml(ticket.key);
      const safeTitle = escapeHtml(ticket.title);
      const safeSession = escapeHtml(ticket.sessionTitle);
      const safeDate = escapeHtml(formatRelativeDate(ticket.createdAt));
      const safeSeverity = escapeHtml(String(ticket.severity || 'N/A').toUpperCase());
      const sevClass = severityClass(ticket.severity);

      const linkHtml = ticket.url
        ? `<a class="jira-ticket-key" href="${escapeHtml(ticket.url)}" target="_blank" rel="noopener noreferrer">${safeKey}</a>`
        : `<span class="jira-ticket-key">${safeKey}</span>`;

      const statusPill = ticket.jiraStatus
        ? `<span class="jira-status-pill${ticket.resolved ? ' done' : ''}">${escapeHtml(ticket.jiraStatus)}</span>`
        : '';

      const feedbackBadge = ticket.feedback
        ? `<span class="jira-ticket-fb-badge" title="Rated ${ticket.feedback.rating}/5">${'★'.repeat(ticket.feedback.rating)}${'☆'.repeat(5 - ticket.feedback.rating)}</span>`
        : '';

      item.innerHTML = `
        <div class="jira-ticket-head">
          ${linkHtml}
          <span class="jira-ticket-sev ${sevClass}">${safeSeverity}</span>
          ${statusPill}
          ${feedbackBadge}
        </div>
        <div class="jira-ticket-title">${safeTitle}</div>
        <div class="jira-ticket-meta">
          <span>${safeSession}</span>
          <span>${safeDate}</span>
        </div>
        <div class="jira-ticket-actions">
          <button class="jira-ticket-trace-btn" title="View trace & feedback">🔍 Trace</button>
          <button class="jira-ticket-open" data-session-id="${ticket.sessionId}">Open Session</button>
        </div>
      `;

      item.querySelector('.jira-ticket-open').addEventListener('click', async () => {
        closeObsPanel();
        const session = { id: ticket.sessionId, title: ticket.sessionTitle };
        await openSession(session);
      });

      item.querySelector('.jira-ticket-trace-btn').addEventListener('click', () => {
        renderTicketTrace(ticket);
      });

      jiraTicketListEl.appendChild(item);
    });
  } catch {
    jiraTicketListEl.innerHTML = '<div class="session-empty">Could not load Jira tickets</div>';
  }
}

// ── Per-ticket trace detail view ─────────────────────────────────────

function renderTicketTrace(ticket) {
  const events = (ticket.traceEvents || []).map(e => {
    let p = e.payload;
    if (typeof p === 'string') try { p = JSON.parse(p); } catch { /* keep as-is */ }
    return { ...e, payload: p };
  });
  ticketTraceDetailEl.classList.remove('hidden');

  // Gather trace data
  const nodes = events.filter(e => e.stage === 'node_enter' || e.stage === 'node_exit');
  const toolCalls = events.filter(e => e.stage === 'tool_call' || e.stage === 'tool_result');
  const llmCalls = events.filter(e => e.stage === 'llm_request' || e.stage === 'llm_response');
  const evalEvt = events.filter(e => e.stage === 'evaluation').pop();
  const metricsEvt = events.filter(e => e.stage === 'run_metrics').pop();
  const jiraEvts = events.filter(e => e.stage === 'jira_issue');
  const ticketEvt = events.filter(e => e.stage === 'ticket').pop();
  const statusEvts = events.filter(e => e.stage === 'status');

  const safeKey = escapeHtml(ticket.key);
  const safeTitle = escapeHtml(ticket.title);

  let html = `
    <div class="trace-header">
      <button class="trace-back-btn" title="Back to ticket list">← Back</button>
      <span class="trace-ticket-key">${safeKey}</span>
      <span class="trace-ticket-title">${safeTitle}</span>
    </div>
  `;

  // Summary metrics
  const metrics = metricsEvt?.payload || {};
  const evaluation = evalEvt?.payload || {};
  if (metrics.total_nodes_traversed || evaluation.efficiency_score) {
    const effScore = evaluation.efficiency_score || 0;
    const effClass = effScore >= 4 ? 'eff-good' : effScore >= 2 ? 'eff-ok' : 'eff-bad';
    html += `<div class="trace-summary">`;
    html += `<span class="eval-score ${effClass}" style="font-size:.85rem">${effScore}/5</span>`;
    html += `<span class="trace-stat">Nodes: <b>${metrics.total_nodes_traversed || 0}</b></span>`;
    html += `<span class="trace-stat">Tools: <b>${metrics.tool_call_count || 0}</b></span>`;
    html += `<span class="trace-stat">LLM: <b>${metrics.llm_response_count || 0}</b></span>`;
    html += `<span class="trace-stat">Time: <b>${metrics.total_time_sec || 0}s</b></span>`;
    html += `</div>`;

    if (evaluation.bottleneck_node && evaluation.bottleneck_node !== 'none') {
      html += `<div class="eval-bottleneck">⚠ Bottleneck: <b>${escapeHtml(evaluation.bottleneck_node)}</b></div>`;
    }
    if (evaluation.suggested_hint) {
      html += `<div class="eval-hint">💡 ${escapeHtml(evaluation.suggested_hint)}</div>`;
    }
  }

  // ── SRE Feedback form (per-ticket) ────────────────────────────────
  html += `<div class="trace-section ticket-feedback-section">`;
  html += `<div class="trace-section-title">📝 Your Feedback</div>`;
  html += `<p class="feedback-desc">Rate how well the agent handled this ticket. Your feedback is injected into future runs so the agent improves over time.</p>`;
  html += `<div class="feedback-stars" data-ticket-key="${safeKey}">`;
  for (let i = 1; i <= 5; i++) {
    html += `<button class="feedback-star" data-value="${i}" title="${i}/5">★</button>`;
  }
  html += `<span class="feedback-star-label"></span>`;
  html += `</div>`;
  html += `<textarea class="feedback-comment" placeholder="What did the agent do well? What should it do differently next time?" rows="3"></textarea>`;
  html += `<div class="feedback-actions">`;
  html += `<button class="feedback-submit-btn" disabled>Submit Feedback</button>`;
  html += `<span class="feedback-status"></span>`;
  html += `</div>`;
  html += `<div class="feedback-existing"></div>`;
  html += `</div>`;

  // Nodes traversed timeline
  const nodeEnters = events.filter(e => e.stage === 'node_enter');
  if (nodeEnters.length) {
    html += `<div class="trace-section">`;
    html += `<div class="trace-section-title">🗺️ Nodes Traversed (${nodeEnters.length})</div>`;
    html += `<div class="trace-node-flow">`;
    nodeEnters.forEach((evt, i) => {
      const name = escapeHtml(evt.payload?.node || evt.payload?.name || 'unknown');
      html += `<span class="trace-node-chip">${name}</span>`;
      if (i < nodeEnters.length - 1) html += `<span class="trace-node-arrow">→</span>`;
    });
    html += `</div></div>`;
  }

  // Tool calls
  const toolCallEvts = events.filter(e => e.stage === 'tool_call');
  if (toolCallEvts.length) {
    html += `<div class="trace-section">`;
    html += `<div class="trace-section-title">⚡ Tool Calls (${toolCallEvts.length})</div>`;
    toolCallEvts.forEach(evt => {
      const p = evt.payload || {};
      const toolName = escapeHtml(p.tool || p.name || 'unknown');
      const inputStr = p.input || p.arguments || '';
      const safeInput = escapeHtml(typeof inputStr === 'string' ? inputStr : JSON.stringify(inputStr, null, 2));
      html += `<div class="trace-tool-item">`;
      html += `<div class="trace-tool-name">${toolName}</div>`;
      if (safeInput) {
        html += `<pre class="trace-tool-input">${safeInput}</pre>`;
      }
      html += `</div>`;
    });
    html += `</div>`;
  }

  // Tool results
  const toolResultEvts = events.filter(e => e.stage === 'tool_result');
  if (toolResultEvts.length) {
    html += `<div class="trace-section">`;
    html += `<div class="trace-section-title">📋 Tool Results (${toolResultEvts.length})</div>`;
    toolResultEvts.forEach(evt => {
      const p = evt.payload || {};
      const toolName = escapeHtml(p.tool || p.name || 'unknown');
      const output = p.output || p.result || '';
      const safeOutput = escapeHtml(typeof output === 'string' ? output : JSON.stringify(output, null, 2));
      html += `<div class="trace-tool-item result">`;
      html += `<div class="trace-tool-name">${toolName}</div>`;
      if (safeOutput) {
        html += `<pre class="trace-tool-output">${safeOutput}</pre>`;
      }
      html += `</div>`;
    });
    html += `</div>`;
  }

  // Status progression
  if (statusEvts.length) {
    html += `<div class="trace-section">`;
    html += `<div class="trace-section-title">📡 Agent Status Log (${statusEvts.length})</div>`;
    html += `<div class="trace-status-log">`;
    statusEvts.forEach(evt => {
      const msg = escapeHtml(evt.payload?.message || evt.payload || '');
      const time = evt.created_at ? new Date(evt.created_at).toLocaleTimeString() : '';
      html += `<div class="trace-status-entry"><span class="trace-time">${time}</span> ${msg}</div>`;
    });
    html += `</div></div>`;
  }

  // Full event log (collapsible)
  html += `<div class="trace-section">`;
  html += `<details class="trace-raw-details">`;
  html += `<summary class="trace-section-title">📜 Full Event Log (${events.length} events)</summary>`;
  html += `<div class="trace-raw-log">`;
  events.forEach(evt => {
    const stage = escapeHtml(evt.stage || '?');
    const time = evt.created_at ? new Date(evt.created_at).toLocaleTimeString() : '';
    const payload = evt.payload ? escapeHtml(JSON.stringify(evt.payload, null, 2)) : '';
    html += `<div class="trace-raw-event">`;
    html += `<span class="trace-raw-stage">${stage}</span>`;
    html += `<span class="trace-time">${time}</span>`;
    if (payload) html += `<pre class="trace-raw-payload">${payload}</pre>`;
    html += `</div>`;
  });
  html += `</div></details></div>`;

  ticketTraceDetailEl.innerHTML = html;

  // Wire up back button
  ticketTraceDetailEl.querySelector('.trace-back-btn').addEventListener('click', () => {
    ticketTraceDetailEl.classList.add('hidden');
    ticketTraceDetailEl.innerHTML = '';
  });

  // ── Wire up feedback form ─────────────────────────────────────────
  const starsContainer = ticketTraceDetailEl.querySelector('.feedback-stars');
  const stars = ticketTraceDetailEl.querySelectorAll('.feedback-star');
  const starLabel = ticketTraceDetailEl.querySelector('.feedback-star-label');
  const commentEl = ticketTraceDetailEl.querySelector('.feedback-comment');
  const submitBtn = ticketTraceDetailEl.querySelector('.feedback-submit-btn');
  const statusEl = ticketTraceDetailEl.querySelector('.feedback-status');
  const existingEl = ticketTraceDetailEl.querySelector('.feedback-existing');
  let selectedRating = 0;

  const starLabels = ['', 'Poor', 'Below avg', 'Average', 'Good', 'Excellent'];
  stars.forEach(star => {
    star.addEventListener('click', () => {
      selectedRating = parseInt(star.dataset.value, 10);
      stars.forEach(s => s.classList.toggle('active', parseInt(s.dataset.value, 10) <= selectedRating));
      starLabel.textContent = starLabels[selectedRating] || '';
      submitBtn.disabled = false;
    });
    star.addEventListener('mouseenter', () => {
      const hv = parseInt(star.dataset.value, 10);
      stars.forEach(s => s.classList.toggle('hover', parseInt(s.dataset.value, 10) <= hv));
    });
    star.addEventListener('mouseleave', () => {
      stars.forEach(s => s.classList.remove('hover'));
    });
  });

  submitBtn.addEventListener('click', async () => {
    if (!selectedRating) return;
    submitBtn.disabled = true;
    statusEl.textContent = 'Submitting…';
    try {
      const res = await fetch(`${API_BASE}/tickets/feedback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ticket_key: ticket.key,
          rating: selectedRating,
          comment: commentEl.value.trim(),
          session_id: ticket.sessionId,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      statusEl.textContent = '✅ Feedback saved — it will be used in future agent runs';
      statusEl.classList.add('success');
      submitBtn.textContent = 'Submitted';
      _loadExistingFeedback(ticket.key, existingEl);
    } catch {
      statusEl.textContent = '❌ Failed to save feedback';
      statusEl.classList.add('error');
      submitBtn.disabled = false;
    }
  });

  // Load existing feedback for this ticket
  _loadExistingFeedback(ticket.key, existingEl);
}

async function _loadExistingFeedback(ticketKey, containerEl) {
  try {
    const res = await fetch(`${API_BASE}/tickets/feedback/${encodeURIComponent(ticketKey)}`);
    if (!res.ok) return;
    const data = await res.json();
    const items = data.feedback || [];
    if (!items.length) {
      containerEl.innerHTML = '';
      return;
    }
    let html = '<div class="feedback-history-title">Previous feedback</div>';
    items.forEach(fb => {
      const stars = '★'.repeat(fb.rating || 0) + '☆'.repeat(5 - (fb.rating || 0));
      const comment = fb.comment ? `<span class="fb-comment">${escapeHtml(fb.comment)}</span>` : '';
      html += `<div class="feedback-history-item"><span class="fb-stars">${stars}</span>${comment}</div>`;
    });
    containerEl.innerHTML = html;
  } catch { /* swallow */ }
}

function _notifyResolved(ticket) {
  // In-page banner
  const banner = document.createElement('div');
  banner.className = 'jira-resolved-toast';
  banner.innerHTML = `✅ <strong>${escapeHtml(ticket.key)}</strong> resolved — <em>${escapeHtml(ticket.title)}</em>`;
  document.body.appendChild(banner);
  setTimeout(() => banner.remove(), 6000);

  // Browser notification (if permission granted)
  if ('Notification' in window && Notification.permission === 'granted') {
    new Notification(`✅ Jira ticket resolved: ${ticket.key}`, {
      body: ticket.title,
      icon: '/favicon.ico',
    });
  }
}

async function loadSessions() {
  try {
    const res  = await fetch(`${API_BASE}/sessions`);
    const data = await res.json();

    sessionListEl.innerHTML = '';

    if (!data.length) {
      sessionListEl.innerHTML = '<div class="session-empty">No past conversations yet</div>';
      return;
    }

    data.forEach(session => {
      const item = document.createElement('div');
      item.className = 'session-item';
      item.dataset.sessionId = session.id;
      if (session.id === (viewingSessionId || currentSessionId)) {
        item.classList.add('active');
      }

      item.innerHTML = `
        <div class="session-item-body">
          <div class="session-item-title">${escapeHtml(session.title)}</div>
          <div class="session-item-date">${formatRelativeDate(session.updated_at)}</div>
        </div>
        <button class="session-delete" data-session-id="${session.id}" title="Delete">✕</button>
      `;

      // Click on the session body → open history view
      item.querySelector('.session-item-body').addEventListener('click', () => {
        openSession(session);
      });

      // Delete button
      item.querySelector('.session-delete').addEventListener('click', async e => {
        e.stopPropagation();
        await deleteSession(session.id);
      });

      sessionListEl.appendChild(item);
    });
  } catch {
    sessionListEl.innerHTML = '<div class="session-empty">Could not load sessions</div>';
  }
}

async function openSession(session) {
  viewingSessionId = session.id;
  isReadOnly       = (session.id !== currentSessionId);

  try {
    const res  = await fetch(`${API_BASE}/sessions/${session.id}`);
    const data = await res.json();

    clearMessages();
    sessionTitleEl.textContent = session.title;
    markActiveSession(session.id);

    (data.messages || []).forEach(msg => {
      appendMessage(msg.role, msg.content, msg.tool_calls || []);
    });

    if (isReadOnly) {
      readonlyBanner.classList.remove('hidden');
      setInputLocked(true);
    } else {
      readonlyBanner.classList.add('hidden');
      setInputLocked(false);
    }
  } catch (err) {
    appendMessage('agent', `⚠️ Could not load session: ${err.message}`);
  }
}

async function deleteSession(sessionId) {
  try {
    await fetch(`${API_BASE}/sessions/${sessionId}`, { method: 'DELETE' });
    // If we deleted the current live session, start fresh
    if (sessionId === currentSessionId) startNewSession();
    // If we deleted the viewed session, go back to new chat
    if (sessionId === viewingSessionId) startNewSession();
    loadSessions();
    loadJiraTickets();
  } catch (err) {
    console.error('Delete session failed', err);
  }
}

// ── Clear messages helper ────────────────────────────────────────────
function clearMessages() {
  // Remove everything except the welcome message and typing indicator
  const welcome = messagesEl.querySelector('.message.agent');
  const typing  = typingEl;
  messagesEl.innerHTML = '';
  if (welcome) messagesEl.appendChild(welcome);
  messagesEl.appendChild(typing);
}

// ── Run Evaluation panel ─────────────────────────────────────────────

/** Render the last evaluation + metrics from the most recent chat response. */
function renderEvaluation(data) {
  const metrics = data.run_metrics || {};
  const evaluation = data.evaluation || {};
  const toolCalls = data.tool_calls || [];
  const toolsUsed = metrics.tools_used || [];

  if (!metrics.total_nodes_traversed && !evaluation.efficiency_score) {
    evaluationPanelEl.innerHTML = '<div class="session-empty">No evaluation data</div>';
    return;
  }

  const effScore = evaluation.efficiency_score || 0;
  const effClass = effScore >= 4 ? 'eff-good' : effScore >= 2 ? 'eff-ok' : 'eff-bad';
  const timeCat = evaluation.time_category || 'normal';

  let html = `<div class="eval-card">`;
  html += `<div class="eval-score-row">`;
  html += `<span class="eval-score ${effClass}">${effScore}/5</span>`;
  html += `<span class="eval-time-badge eval-time-${timeCat}">${timeCat}</span>`;
  html += `</div>`;

  // Metrics summary
  html += `<div class="eval-metrics">`;
  html += `<span>Nodes: <b>${metrics.total_nodes_traversed || 0}</b></span>`;
  html += `<span>Tools: <b>${metrics.tool_call_count || 0}</b></span>`;
  html += `<span>LLM calls: <b>${metrics.llm_response_count || 0}</b></span>`;
  html += `<span>Regen loops: <b>${metrics.regeneration_count || 0}</b></span>`;
  html += `<span>Time: <b>${metrics.total_time_sec || 0}s</b></span>`;
  html += `</div>`;

  // ── Detailed tool usage breakdown ──────────────────────────────────
  // Prefer tools_used from run_metrics (has per-call detail), fall back to tool_calls from response
  const toolBreakdown = toolsUsed.length ? toolsUsed : _buildToolBreakdownFromCalls(toolCalls);
  if (toolBreakdown.length) {
    html += `<div class="eval-tools-detail">`;
    html += `<div class="eval-tools-title">⚡ Tool Usage Breakdown</div>`;
    html += `<table class="eval-tools-table">`;
    html += `<thead><tr><th>Tool</th><th>Calls</th><th>Details</th></tr></thead>`;
    html += `<tbody>`;
    for (const t of toolBreakdown) {
      const name = escapeHtml(t.name || 'unknown');
      const count = t.count || (t.calls ? t.calls.length : 1);
      // Build a compact detail for each call
      let detailHtml = '';
      const calls = t.calls || [];
      if (calls.length) {
        detailHtml = `<div class="eval-tool-calls">`;
        calls.forEach((c, i) => {
          const inputStr = c.input ? (typeof c.input === 'string' ? c.input : JSON.stringify(c.input)) : '';
          const outputStr = c.output || '';
          detailHtml += `<details class="eval-tool-call-item">`;
          detailHtml += `<summary>Call ${i + 1}${inputStr ? ` — <span class="eval-tool-input-hint">${escapeHtml(inputStr.slice(0, 80))}${inputStr.length > 80 ? '…' : ''}</span>` : ''}</summary>`;
          if (inputStr) {
            detailHtml += `<div class="eval-tool-section"><span class="eval-tool-label">Input:</span><pre class="eval-tool-pre">${escapeHtml(inputStr.length > 500 ? inputStr.slice(0, 500) + '…' : inputStr)}</pre></div>`;
          }
          if (outputStr) {
            detailHtml += `<div class="eval-tool-section"><span class="eval-tool-label">Output:</span><pre class="eval-tool-pre">${escapeHtml(outputStr.length > 500 ? outputStr.slice(0, 500) + '…' : outputStr)}</pre></div>`;
          }
          detailHtml += `</details>`;
        });
        detailHtml += `</div>`;
      }
      html += `<tr>`;
      html += `<td><code class="eval-tool-name">${name}</code></td>`;
      html += `<td class="eval-tool-count">${count}</td>`;
      html += `<td>${detailHtml || '<span class="text-muted">—</span>'}</td>`;
      html += `</tr>`;
    }
    html += `</tbody></table>`;
    html += `</div>`;
  }

  // Node timings breakdown
  const nodeTimings = metrics.node_timings || {};
  const nodeCounts = metrics.node_call_counts || {};
  const nodeNames = Object.keys(nodeTimings);
  if (nodeNames.length) {
    html += `<div class="eval-nodes-detail">`;
    html += `<div class="eval-tools-title">🗺️ Node Timings</div>`;
    html += `<table class="eval-tools-table">`;
    html += `<thead><tr><th>Node</th><th>Calls</th><th>Time</th></tr></thead>`;
    html += `<tbody>`;
    // Sort by time descending
    nodeNames.sort((a, b) => (nodeTimings[b] || 0) - (nodeTimings[a] || 0));
    for (const n of nodeNames) {
      html += `<tr>`;
      html += `<td><code>${escapeHtml(n)}</code></td>`;
      html += `<td class="eval-tool-count">${nodeCounts[n] || '—'}</td>`;
      html += `<td>${nodeTimings[n]}s</td>`;
      html += `</tr>`;
    }
    html += `</tbody></table>`;
    html += `</div>`;
  }

  // Bottleneck
  if (evaluation.bottleneck_node && evaluation.bottleneck_node !== 'none') {
    html += `<div class="eval-bottleneck">⚠ Bottleneck: <b>${evaluation.bottleneck_node}</b></div>`;
  }

  // Wasted steps
  if (evaluation.wasted_steps && evaluation.wasted_steps.length > 0) {
    html += `<div class="eval-wasted"><b>Wasted steps:</b><ul>`;
    for (const s of evaluation.wasted_steps) {
      html += `<li>${escapeHtml(s)}</li>`;
    }
    html += `</ul></div>`;
  }

  // Suggested hint
  if (evaluation.suggested_hint) {
    html += `<div class="eval-hint">💡 <em>${escapeHtml(evaluation.suggested_hint)}</em></div>`;
  }

  html += `</div>`;
  evaluationPanelEl.innerHTML = html;
}

/** Build a tool breakdown from the flat tool_calls array (fallback when tools_used is missing). */
function _buildToolBreakdownFromCalls(toolCalls) {
  if (!toolCalls || !toolCalls.length) return [];
  const map = {};
  for (const tc of toolCalls) {
    const name = tc.tool || 'unknown';
    if (!map[name]) map[name] = { name, count: 0, calls: [] };
    map[name].count++;
    map[name].calls.push({
      input: tc.input ? (typeof tc.input === 'string' ? tc.input : JSON.stringify(tc.input)) : '',
      output: tc.output || '',
    });
  }
  return Object.values(map);
}

/** Load evaluation for the active/viewed session from trace events. */
async function loadEvaluationFromTrace() {
  const sid = viewingSessionId || currentSessionId;
  if (!sid) return;
  try {
    const res = await fetch(`${API_BASE}/sessions/${sid}/trace`);
    if (!res.ok) return;
    const { events } = await res.json();
    const evalEvt = events.filter(e => e.stage === 'evaluation').pop();
    const metricsEvt = events.filter(e => e.stage === 'run_metrics').pop();
    if (evalEvt || metricsEvt) {
      // Also try to load tool_calls from messages for fallback detail
      let toolCalls = [];
      try {
        const msgRes = await fetch(`${API_BASE}/sessions/${sid}`);
        if (msgRes.ok) {
          const session = await msgRes.json();
          const msgs = session.messages || [];
          for (const m of msgs) {
            if (m.role === 'agent' && m.tool_calls) toolCalls = toolCalls.concat(m.tool_calls);
          }
        }
      } catch { /* ignore — tool_calls fallback is optional */ }
      renderEvaluation({
        run_metrics: metricsEvt ? metricsEvt.payload : {},
        evaluation: evalEvt ? evalEvt.payload : {},
        tool_calls: toolCalls,
      });
    } else {
      evaluationPanelEl.innerHTML = '<div class="session-empty">No evaluation for this session</div>';
    }
  } catch (err) {
    console.error('Load evaluation failed', err);
  }
}

// ── Feedback hints panel ─────────────────────────────────────────────

async function loadFeedbackHints() {
  try {
    const res = await fetch(`${API_BASE}/feedback/hints`);
    if (!res.ok) return;
    const { content } = await res.json();
    if (content && content.trim()) {
      // Show a preview (first 6 non-empty, non-comment lines)
      const lines = content.split('\n')
        .map(l => l.trim())
        .filter(l => l && !l.startsWith('#') && !l.startsWith('<!--') && !l.startsWith('```'));
      if (lines.length > 0) {
        let html = '<ul class="hints-list">';
        for (const l of lines.slice(0, 6)) {
          html += `<li>${escapeHtml(l)}</li>`;
        }
        if (lines.length > 6) html += `<li class="hints-more">+${lines.length - 6} more…</li>`;
        html += '</ul>';
        hintsPreviewEl.innerHTML = html;
      } else {
        hintsPreviewEl.innerHTML = '<div class="session-empty">No hints configured</div>';
      }
    } else {
      hintsPreviewEl.innerHTML = '<div class="session-empty">No hints configured</div>';
    }
  } catch (err) {
    console.error('Load hints failed', err);
  }
}

async function openHintsEditor() {
  try {
    const res = await fetch(`${API_BASE}/feedback/hints`);
    if (!res.ok) return;
    const { content } = await res.json();
    hintsEditor.value = content || '';
  } catch (err) {
    hintsEditor.value = '';
  }
  hintsModal.style.display = 'flex';
}

async function saveHints() {
  const content = hintsEditor.value;
  try {
    await fetch(`${API_BASE}/feedback/hints`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content }),
    });
    hintsModal.style.display = 'none';
    loadFeedbackHints();
  } catch (err) {
    console.error('Save hints failed', err);
  }
}

editHintsBtn.addEventListener('click', openHintsEditor);
hintsSaveBtn.addEventListener('click', saveHints);
hintsCancelBtn.addEventListener('click', () => { hintsModal.style.display = 'none'; });
hintsModalClose.addEventListener('click', () => { hintsModal.style.display = 'none'; });

// ── Learnings panel ──────────────────────────────────────────────────

async function loadLearnings() {
  try {
    const res = await fetch(`${API_BASE}/feedback/learnings?limit=10`);
    if (!res.ok) return;
    const { learnings } = await res.json();
    if (!learnings || learnings.length === 0) {
      learningsListEl.innerHTML = '<div class="session-empty">No learnings yet</div>';
      return;
    }

    let html = '';
    for (const l of learnings) {
      const ev = l.evaluation || {};
      const m = l.metrics || {};
      const score = ev.efficiency_score || 0;
      const effClass = score >= 4 ? 'eff-good' : score >= 2 ? 'eff-ok' : 'eff-bad';
      html += `<div class="learning-item">`;
      html += `<div class="learning-head">`;
      html += `<span class="eval-score ${effClass}" style="font-size:.75rem">${score}/5</span>`;
      html += `<span class="learning-title">${escapeHtml(l.ticket_title || 'Untitled')}</span>`;
      html += `<span class="jira-ticket-sev sev-${(l.severity || 'n-a').toLowerCase().replace('/', '-')}">${l.severity || 'N/A'}</span>`;
      html += `</div>`;
      if (ev.suggested_hint) {
        html += `<div class="learning-hint">💡 ${escapeHtml(ev.suggested_hint)}</div>`;
      }
      html += `<div class="eval-metrics" style="margin-top:4px">`;
      html += `<span>Nodes: ${m.total_nodes_traversed || '?'}</span>`;
      html += `<span>Tools: ${m.tool_call_count || '?'}</span>`;
      html += `</div>`;
      html += `</div>`;
    }
    learningsListEl.innerHTML = `<div class="learnings-grid">${html}</div>`;
  } catch (err) {
    console.error('Load learnings failed', err);
  }
}

refreshEvalBtn.addEventListener('click', loadEvaluationFromTrace);
refreshLearningsBtn.addEventListener('click', loadLearnings);

// ── Manual Jira ticket creation from chat message ───────────────────
async function createJiraFromMessage(text, btnEl, pipelineData = {}) {
  const ticket = pipelineData.ticket || {};
  const jiraMarkdown = pipelineData.jira_ticket_markdown || '';

  // Use pipeline-generated ticket data when available, else fall back to raw text
  const summary = (ticket.title || '').trim()
    || text.split('\n').find(l => l.trim())?.replace(/^#+\s*/, '').replace(/\*+/g, '').trim().slice(0, 200)
    || 'SRE Incident Analysis';
  const description = jiraMarkdown || text;
  const severity = ticket.severity || 'N/A';

  btnEl.disabled = true;
  btnEl.textContent = '⏳ Creating…';
  btnEl.classList.remove('error');

  try {
    const res = await fetch(`${API_BASE}/jira/create-from-message`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        summary,
        description,
        severity,
        session_id: currentSessionId,
      }),
    });
    const data = await res.json();
    if (data.status === 'created' && data.key) {
      btnEl.className = 'create-jira-btn success';
      btnEl.innerHTML = `✓ <a href="${escapeHtml(data.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(data.key)}</a>`;
      loadJiraTickets();
    } else {
      btnEl.disabled = false;
      btnEl.textContent = `⚠ ${data.reason || 'Failed'}`;
      btnEl.className = 'create-jira-btn error';
    }
  } catch (err) {
    btnEl.disabled = false;
    btnEl.textContent = '⚠ Network error';
    btnEl.className = 'create-jira-btn error';
  }
}

// ── Observability panel toggle ───────────────────────────────────────
function openObsPanel() {
  obsPanelEl.classList.remove('hidden');
  chatAreaEl.style.display    = 'none';
  historyPanelEl.style.display = 'none';
  obsBtn.classList.add('active');
  loadJiraTickets();
  loadEvaluationFromTrace();
  loadFeedbackHints();
  loadLearnings();
}

function closeObsPanel() {
  obsPanelEl.classList.add('hidden');
  chatAreaEl.style.display    = '';
  historyPanelEl.style.display = '';
  obsBtn.classList.remove('active');
}

function toggleObsPanel() {
  if (obsPanelEl.classList.contains('hidden')) openObsPanel();
  else closeObsPanel();
}

obsBtn.addEventListener('click', toggleObsPanel);
obsCloseBtn.addEventListener('click', closeObsPanel);

obsTabBtns.forEach(btn => {
  btn.addEventListener('click', () => {
    obsTabBtns.forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    document.querySelectorAll('.obs-section').forEach(s => s.classList.add('hidden'));
    document.getElementById(`obs-tab-${btn.dataset.tab}`).classList.remove('hidden');
  });
});

// ── Utility: escapeHtml ──────────────────────────────────────────────
function escapeHtml(str) {
  const div = document.createElement('div');
  div.textContent = str;
  return div.innerHTML;
}

// ── Init ─────────────────────────────────────────────────────────────
startNewSession();   // creates initial session UUID
checkHealth();
loadIncidents();
loadSessions();
loadJiraTickets();
// Obs data loads on demand (when panel opens)
// Poll every 15 seconds
setInterval(() => {
  checkHealth();
  loadIncidents();
  loadSessions();
  loadJiraTickets();
}, 15_000);
