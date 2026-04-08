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
const typingEl          = document.getElementById('typing-indicator');
const incidentListEl    = document.getElementById('incident-list');
const agentStatusEl     = document.getElementById('agent-status');
const modelLabelEl      = document.getElementById('model-label');
const refreshIncBtn     = document.getElementById('refresh-incidents');
const clearChatBtn      = document.getElementById('clear-chat');
const sessionListEl     = document.getElementById('session-list');
const refreshSessionsBtn= document.getElementById('refresh-sessions');
const newChatBtn        = document.getElementById('new-chat-btn');
const sessionTitleEl    = document.getElementById('session-title');
const readonlyBanner    = document.getElementById('readonly-banner');
const resumeChatBtn     = document.getElementById('resume-chat-btn');

// ── Session state ────────────────────────────────────────────────────
let currentSessionId  = null;   // UUID for the active live session
let viewingSessionId  = null;   // UUID of a historical session being viewed (read-only)
let isReadOnly        = false;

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
function appendMessage(role, text, toolCalls = []) {
  const wrapper   = document.createElement('div');
  wrapper.className = `message ${role}`;

  const avatar = document.createElement('div');
  avatar.className = 'avatar';
  avatar.textContent = role === 'user' ? 'YOU' : 'SRE';

  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.innerHTML = `<p>${renderMarkdown(text)}</p>`;

  // Tool calls disclosure
  if (toolCalls.length > 0) {
    const tc = document.createElement('div');
    tc.className = 'tool-calls';

    const toggle = document.createElement('button');
    toggle.className = 'tool-calls-toggle';
    toggle.textContent = `⚡ ${toolCalls.length} tool call${toolCalls.length > 1 ? 's' : ''}`;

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
    tc.appendChild(toggle);
    tc.appendChild(body);
    bubble.appendChild(tc);
  }

  wrapper.appendChild(avatar);
  wrapper.appendChild(bubble);

  // Insert before typing indicator
  messagesEl.insertBefore(wrapper, typingEl);
  scrollToBottom();
  return wrapper;
}

function scrollToBottom() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function setTyping(visible) {
  typingEl.classList.toggle('hidden', !visible);
  if (visible) scrollToBottom();
}

function setInputLocked(locked) {
  inputEl.disabled = locked;
  sendBtn.disabled = locked;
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
  if (!trimmed || isReadOnly) return;

  // Ensure we have a session id before the first message
  if (!currentSessionId) currentSessionId = generateUUID();

  appendMessage('user', trimmed);
  inputEl.value = '';
  autoResize();
  setInputLocked(true);
  setTyping(true);

  try {
    const res = await fetch(`${API_BASE}/chat`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ message: trimmed, session_id: currentSessionId }),
    });

    if (!res.ok) {
      const err = await res.text();
      throw new Error(`HTTP ${res.status}: ${err}`);
    }

    const data = await res.json();
    // Backend confirms / assigns the session id
    if (data.session_id) currentSessionId = data.session_id;

    setTyping(false);
    appendMessage('agent', data.response || '(no response)', data.tool_calls || []);

    // Update title from first message (~72 chars)
    if (sessionTitleEl.textContent === 'New Conversation') {
      sessionTitleEl.textContent = trimmed.length > 60
        ? trimmed.slice(0, 60) + '…' : trimmed;
    }

    loadIncidents();
    loadSessions();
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

resumeChatBtn.addEventListener('click', () => {
  // Start a brand-new session pre-seeded with the first user message of the viewed session
  startNewSession();
});

document.querySelectorAll('.quick-btn').forEach(btn => {
  btn.addEventListener('click', () => sendMessage(btn.dataset.prompt));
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

// ── Init ─────────────────────────────────────────────────────────────
startNewSession();   // creates initial session UUID
checkHealth();
loadIncidents();
loadSessions();
// Poll every 15 seconds
setInterval(() => { checkHealth(); loadIncidents(); loadSessions(); }, 15_000);
