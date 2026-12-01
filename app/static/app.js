const state = {
  videos: [], videoFolders: [], channelFolders: [], channelsVideoRoot: '',
  selectedFolderFilter: 'all', videoPlatformFilter: 'all', videoStatusFilter: 'all',
  videoSort: 'folder',
  videoViewMode: localStorage.getItem('shorts_video_view') || 'grid',
  selectedVideoIds: [],
  batchQueue: [],
  detailVideoId: null,
  accounts: [], jobs: [], pendingPublish: null,
  autoLoop: { enabled: false, sleep_minutes: 120, last_run_at: '', next_run_at: '', last_summary: '', running: false },
  settingsAccountId: null, folderAccountId: null, disconnectAccountId: null,
  previewOwnerEmail: '', oauthPanelOpen: false, fbOauthPanelOpen: false,
};
const $ = (id) => document.getElementById(id);

const platformMeta = {
  youtube: { label: 'YouTube', short: 'YT', icon: '▶', css: 'youtube' },
  tiktok: { label: 'TikTok', short: 'TT', icon: '♪', css: 'tiktok' },
  facebook: { label: 'Facebook Page', short: 'FB', icon: 'f', css: 'facebook' },
};
const statusLabels = {
  pending: 'Chờ đăng', running: 'Đang xử lý', processing: 'Chờ nền tảng xác nhận',
  success: 'Đã đăng', draft_uploaded: 'Đã gửi Inbox',
  completed: 'Hoàn tất', failed: 'Thất bại', partial: 'Một phần thành công', cancelled: 'Đã hủy'
};

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
}
function toast(message, type = 'success') {
  const el = document.createElement('div'); el.className = `toast ${type}`; el.textContent = message;
  $('toast-region').appendChild(el); setTimeout(() => el.remove(), 4300);
}
async function api(path, options = {}) {
  const response = await fetch(path, options);
  const contentType = response.headers.get('content-type') || '';
  const data = contentType.includes('application/json') ? await response.json() : await response.text();
  if (!response.ok) throw new Error(typeof data === 'object' ? (data.detail || data.message || `HTTP ${response.status}`) : data);
  return data;
}
function formatBytes(bytes) {
  if (!bytes) return '0 B';
  const units = ['B','KB','MB','GB']; const i = Math.min(3, Math.floor(Math.log(bytes)/Math.log(1024)));
  return `${(bytes/Math.pow(1024,i)).toFixed(i ? 1 : 0)} ${units[i]}`;
}
function formatDuration(seconds) {
  if (seconds == null) return 'Chưa phân tích';
  const m = Math.floor(seconds/60), s = Math.floor(seconds%60);
  return `${m}:${String(s).padStart(2,'0')}`;
}
function dateTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('vi-VN', { dateStyle:'medium', timeStyle:'short' });
}
function statusBadge(status) { return `<span class="job-status ${escapeHtml(status)}">${escapeHtml(statusLabels[status] || status)}</span>`; }

function showSection(name) {
  document.querySelectorAll('.page-section').forEach(el => el.classList.toggle('active', el.id === `section-${name}`));
  document.querySelectorAll('.nav-item').forEach(el => el.classList.toggle('active', el.dataset.nav === name));
  const headings = {overview:'Tổng quan',creator:'Tạo video',videos:'Thư viện video',publish:'Tạo lịch đăng',accounts:'Tài khoản',history:'Lịch sử đăng'};
  $('page-heading').textContent = headings[name] || 'Shorts Manager';
  if (location.hash !== `#${name}`) history.replaceState(null, '', `#${name}`);
  if (name === 'publish') renderTargets();
  if (name === 'creator') {
    const frame = $('creator-frame');
    if (frame && !frame.getAttribute('src')) {
      frame.setAttribute('src', '/creator/');
    }
  }
}

document.querySelectorAll('[data-nav]').forEach(el => el.addEventListener('click', e => { e.preventDefault(); showSection(el.dataset.nav); }));
document.querySelectorAll('[data-goto]').forEach(el => el.addEventListener('click', () => showSection(el.dataset.goto)));
$('quick-publish').addEventListener('click', () => showSection('publish'));

async function loadAll() {
  try {
    const [stats, videos, videoFolders, channelFoldersData, accounts, jobs, system, autoLoop] = await Promise.all([
      api('/api/stats'), api('/api/videos'), api('/api/video-folders'), api('/api/channel-folders'), api('/api/accounts'), api('/api/jobs'), api('/api/system'), api('/api/auto-loop')
    ]);
    state.videos = videos; state.videoFolders = videoFolders;
    state.channelFolders = channelFoldersData.folders || [];
    state.channelsVideoRoot = channelFoldersData.root || system.channels_video_root || '';
    state.accounts = accounts; state.jobs = jobs; state.autoLoop = autoLoop;
    renderAutoLoopBadge();
    $('stat-videos').textContent = stats.videos;
    $('stat-accounts').textContent = stats.accounts;
    $('stat-pending').textContent = stats.pending;
    $('stat-failed').textContent = stats.failed;
    $('storage-path').textContent = system.storage_dir;
    if (system.facebook_redirect_uri) {
      $('fb-oauth-redirect-hint').dataset.uri = system.facebook_redirect_uri;
      $('fb-oauth-redirect-hint').textContent = `Valid OAuth Redirect URI: ${system.facebook_redirect_uri} · bấm để sao chép`;
    }
    $('system-time').textContent = new Date().toLocaleString('vi-VN', {dateStyle:'medium', timeStyle:'short'});
    if (!system.youtube_configured) {
      state.oauthPanelOpen = true;
      $('youtube-oauth-panel').classList.remove('hidden');
    } else if (!state.oauthPanelOpen) {
      $('youtube-oauth-panel').classList.add('hidden');
    }
    renderVideoFolders(); renderVideos(); renderAccounts(); renderVideoSelect(); renderTargets(); renderJobs(); renderRecentJobs(); renderYouTubeLimitAlert();
  } catch (error) { toast(`Không tải được dữ liệu: ${error.message}`, 'error'); }
}

function shortErrorLabel(raw) {
  const text = String(raw || '').trim();
  if (!text) return '';
  if (text.includes('uploadLimitExceeded')) {
    return '⚠ YouTube từ chối (uploadLimitExceeded): Đã vượt giới hạn số video tải lên trong 24h.';
  }
  if (text.includes('quotaExceeded')) {
    return '⚠ YouTube từ chối (quotaExceeded): Đã hết hạn mức YouTube API trong ngày.';
  }
  return text.length > 110 ? `${text.slice(0, 107)}...` : text;
}

let dismissedYtLimitSignature = '';

function renderYouTubeLimitAlert() {
  const banner = $('youtube-limit-alert');
  if (!banner) return;
  const limitTargets = [];
  for (const job of state.jobs) {
    if (job.status === 'cancelled') continue;
    for (const t of (job.targets || [])) {
      if (t.platform === 'youtube' && t.status === 'failed') {
        const err = String(t.error || '');
        if (err.includes('uploadLimitExceeded') || err.includes('quotaExceeded')) {
          limitTargets.push({ job, target: t, reason: err.includes('uploadLimitExceeded') ? 'uploadLimitExceeded' : 'quotaExceeded' });
        }
      }
    }
  }
  if (!limitTargets.length) {
    banner.classList.add('hidden');
    banner.innerHTML = '';
    return;
  }
  const latest = limitTargets[0];
  const signature = `${limitTargets.length}:${latest.target.updated_at || latest.job.id}`;
  if (dismissedYtLimitSignature === signature) {
    banner.classList.add('hidden');
    return;
  }
  const isUploadLimit = limitTargets.some(x => x.reason === 'uploadLimitExceeded');
  const channels = [...new Set(limitTargets.map(x => {
    const acc = state.accounts.find(a => a.id === x.target.account_id);
    return acc ? acc.name : 'YouTube';
  }))];
  const title = isUploadLimit
    ? `YouTube từ chối tải lên: Đã chạm giới hạn upload trong ngày (uploadLimitExceeded)`
    : `YouTube từ chối tải lên: Hết hạn mức API trong ngày (quotaExceeded)`;
  const advice = isUploadLimit
    ? `Có <b>${limitTargets.length} video</b> bị từ chối trên kênh <b>${escapeHtml(channels.join(', '))}</b> vì kênh đã vượt số video được phép tải lên trong 24 giờ qua. Hãy giãn khoảng cách đăng / giảm số video mỗi ngày trong Auto-Loop, hoặc chờ ~24 giờ để YouTube mở lại hạn mức.`
    : `Có <b>${limitTargets.length} video</b> bị từ chối trên kênh <b>${escapeHtml(channels.join(', '))}</b> vì dự án Google API đã hết 10.000 units/ngày. Hạn mức sẽ tự reset vào 0h giờ Thái Bình Dương (~14h–15h giờ VN).`;

  banner.classList.remove('hidden');
  banner.innerHTML = `
    <div class="yt-limit-alert-icon">⚠</div>
    <div class="yt-limit-alert-body">
      <strong>${title}</strong>
      <p>${advice}</p>
    </div>
    <div class="yt-limit-alert-actions">
      <button class="button button-secondary" type="button" id="yt-alert-autoloop">⚙ Chỉnh Auto-Loop</button>
      <button class="button button-secondary" type="button" id="yt-alert-view-failed">Xem ${limitTargets.length} video lỗi</button>
      <button class="icon-button" type="button" id="yt-alert-dismiss" title="Ẩn cảnh báo">×</button>
    </div>
  `;
  $('yt-alert-autoloop')?.addEventListener('click', () => openAutoLoopModal());
  $('yt-alert-view-failed')?.addEventListener('click', () => {
    state.videoStatusFilter = 'failed';
    document.querySelectorAll('[data-status-filter]').forEach(b => {
      b.classList.toggle('active', b.dataset.statusFilter === 'failed');
    });
    const ytAcc = state.accounts.find(a => a.platform === 'youtube');
    if (ytAcc) state.selectedFolderFilter = `account:${ytAcc.id}`;
    showSection('videos');
    renderVideoFolders();
    renderVideos();
  });
  $('yt-alert-dismiss')?.addEventListener('click', () => {
    dismissedYtLimitSignature = signature;
    banner.classList.add('hidden');
  });
}

function activeSelectedAccountId() {
  return state.selectedFolderFilter.startsWith('account:')
    ? state.selectedFolderFilter.slice('account:'.length)
    : '';
}

function buildVideoPublishIndex(accountIdFilter = '') {
  const index = new Map();
  for (const job of state.jobs) {
    if (job.status === 'cancelled') continue;
    const targets = accountIdFilter
      ? (job.targets || []).filter(t => t.account_id === accountIdFilter)
      : (job.targets || []);
    if (!targets.length) continue;
    if (!index.has(job.video_id)) {
      index.set(job.video_id, {
        published: new Set(),
        running: new Set(),
        scheduled: new Set(),
        failed: new Set(),
        publishedUrl: '',
        failedJobId: '',
        failedError: '',
        jobs: [],
      });
    }
    const entry = index.get(job.video_id);
    entry.jobs.push(job);
    for (const t of targets) {
      if (t.status === 'success' || t.status === 'draft_uploaded') {
        entry.published.add(t.platform);
        if (!entry.publishedUrl && t.result_url && t.result_url.startsWith('https://')) {
          entry.publishedUrl = t.result_url;
        }
      } else if (t.status === 'running' || t.status === 'processing') {
        entry.running.add(t.platform);
      } else if (t.status === 'pending') {
        entry.scheduled.add(t.platform);
      } else if (t.status === 'failed') {
        entry.failed.add(t.platform);
        if (!entry.failedJobId && !['running', 'processing'].includes(job.status)) {
          entry.failedJobId = job.id;
        }
        if (!entry.failedError && t.error) {
          entry.failedError = t.error;
        }
      }
    }
  }
  return index;
}

function videoOverallStatus(info) {
  if (!info) return 'unpublished';
  if (info.failed.size > 0 && info.published.size === 0 && info.scheduled.size === 0 && info.running.size === 0) return 'failed';
  if (info.published.size > 0) return 'published';
  if (info.running.size > 0 || info.scheduled.size > 0) return 'scheduled';
  if (info.failed.size > 0) return 'failed';
  return 'unpublished';
}

function renderVideoStatusBadges(info) {
  const st = videoOverallStatus(info);
  if (st === 'unpublished') {
    return `<span class="pub-badge unpublished">★ Chưa đăng</span>`;
  }
  if (st === 'failed') {
    return `<span class="pub-badge failed">✕ Lỗi đăng</span>`;
  }
  const chips = [];
  for (const p of info.published) {
    const m = platformMeta[p] || { label: p };
    chips.push(`<span class="pub-badge published">✓ Đã đăng ${m.label === 'Facebook Page' ? 'Facebook' : m.label}</span>`);
  }
  for (const p of info.running) {
    if (info.published.has(p)) continue;
    chips.push(`<span class="pub-badge running">⟳ Đang đăng...</span>`);
  }
  for (const p of info.scheduled) {
    if (info.published.has(p) || info.running.has(p)) continue;
    chips.push(`<span class="pub-badge scheduled">◷ Chờ lịch</span>`);
  }
  return chips.join('');
}

function accountVideoFolder(account) {
  if (!account?.folder_path) return null;
  return state.videoFolders.find(f => f.path === account.folder_path) || null;
}

function videosForAccount(account) {
  const folder = accountVideoFolder(account);
  if (!folder) return [];
  const lang = (account?.language || '').toLowerCase();
  return state.videos.filter(v => {
    if (v.source_folder_id !== folder.id) return false;
    if (lang && v.language && v.language.toLowerCase() !== lang) return false;
    return true;
  });
}

function countAccountsByPlatform(platform) {
  if (platform === 'all') return state.accounts.length;
  return state.accounts.filter(a => a.platform === platform).length;
}

function renderVideoFolders() {
  const container = $('video-folders-list');
  const standaloneCount = state.videos.filter(v => !v.source_folder_id).length;

  const visibleAccounts = state.videoPlatformFilter === 'all'
    ? state.accounts
    : state.accounts.filter(a => a.platform === state.videoPlatformFilter);

  const unlinkedFolders = state.videoPlatformFilter === 'all'
    ? state.videoFolders.filter(f => !(f.linked_accounts || []).length)
    : [];

  $('folder-count-badge').textContent = String(visibleAccounts.length);
  $('pf-count-all').textContent = String(countAccountsByPlatform('all'));
  $('pf-count-youtube').textContent = String(countAccountsByPlatform('youtube'));
  $('pf-count-facebook').textContent = String(countAccountsByPlatform('facebook'));
  $('pf-count-tiktok').textContent = String(countAccountsByPlatform('tiktok'));
  if ($('library-subtitle')) {
    $('library-subtitle').textContent = `${state.videos.length} video · ${state.videoFolders.length} thư mục · Đang quản lý nội dung trên ${state.accounts.length} kênh`;
  }

  // Validate current selection
  const sel = state.selectedFolderFilter;
  if (sel.startsWith('account:')) {
    const accId = sel.slice('account:'.length);
    if (!visibleAccounts.some(a => a.id === accId)) state.selectedFolderFilter = 'all';
  } else if (sel.startsWith('folder:')) {
    const fId = sel.slice('folder:'.length);
    if (!unlinkedFolders.some(f => f.id === fId)) state.selectedFolderFilter = 'all';
  } else if (sel === 'standalone' && standaloneCount === 0) {
    state.selectedFolderFilter = 'all';
  } else if (!['all', 'standalone'].includes(sel)) {
    state.selectedFolderFilter = 'all';
  }

  const filteredTotal = state.videoPlatformFilter === 'all'
    ? state.videos.length
    : (() => {
        const ids = new Set();
        for (const a of visibleAccounts) {
          for (const v of videosForAccount(a)) ids.add(v.id);
        }
        return ids.size;
      })();

  const allItem = `
    <div class="folder-nav-item${state.selectedFolderFilter === 'all' ? ' active' : ''}" data-select-folder="all">
      <div class="folder-nav-icon neutral">⊞</div>
      <div class="folder-nav-main">
        <div class="folder-nav-title"><b>Tất cả video</b><span class="folder-nav-count">${filteredTotal}</span></div>
        <div class="folder-nav-sub">${state.videoPlatformFilter === 'all' ? 'Toàn bộ thư viện video' : `Tất cả kênh ${platformMeta[state.videoPlatformFilter]?.label || ''}`}</div>
      </div>
    </div>`;

  const accountItems = visibleAccounts.map(acc => {
    const pMeta = platformMeta[acc.platform] || { icon: '◎', short: acc.platform.toUpperCase(), label: acc.platform, css: 'neutral' };
    const count = videosForAccount(acc).length;
    const shortFolder = acc.folder_path ? (acc.folder_path.split('/').filter(Boolean).pop() || acc.folder_path) : '';
    const langTag = acc.language ? ` · ${acc.language.toUpperCase()}` : '';
    const subText = !acc.folder_path
      ? 'Chưa liên kết thư mục'
      : (!acc.folder_exists ? `⚠ Thiếu thư mục: ${shortFolder}` : `📁 ${shortFolder}${langTag}`);
    const key = `account:${acc.id}`;
    const active = state.selectedFolderFilter === key ? ' active' : '';
    const missing = acc.folder_path && !acc.folder_exists ? ' missing' : '';
    return `
      <div class="folder-nav-item${active}${missing}" data-select-folder="${key}" title="${escapeHtml(acc.folder_path || 'Chưa liên kết thư mục')}">
        <div class="folder-nav-icon ${pMeta.css}" title="${pMeta.label}">${pMeta.icon}</div>
        <div class="folder-nav-main">
          <div class="folder-nav-title"><b>${escapeHtml(acc.name)}</b><span class="folder-nav-count">${count}</span></div>
          <div class="folder-nav-sub">${escapeHtml(subText)}</div>
        </div>
      </div>`;
  }).join('');

  const unlinkedSection = unlinkedFolders.length ? `
    <div class="folder-nav-divider">Thư mục chưa gắn kênh</div>
    ${unlinkedFolders.map(folder => {
      const shortName = folder.path.split('/').filter(Boolean).pop() || folder.path;
      const key = `folder:${folder.id}`;
      const active = state.selectedFolderFilter === key ? ' active' : '';
      return `
        <div class="folder-nav-item${active}${folder.exists ? '' : ' missing'}" data-select-folder="${key}" title="${escapeHtml(folder.path)}">
          <div class="folder-nav-icon neutral">📁</div>
          <div class="folder-nav-main">
            <div class="folder-nav-title"><b>${escapeHtml(shortName)}</b><span class="folder-nav-count">${folder.video_count}</span></div>
            <div class="folder-nav-sub">${folder.exists ? 'Chưa liên kết kênh' : '⚠ Không tìm thấy thư mục'}</div>
          </div>
        </div>`;
    }).join('')}` : '';

  const standaloneItem = standaloneCount > 0 && state.videoPlatformFilter === 'all' ? `
    <div class="folder-nav-item${state.selectedFolderFilter === 'standalone' ? ' active' : ''}" data-select-folder="standalone">
      <div class="folder-nav-icon neutral">▤</div>
      <div class="folder-nav-main">
        <div class="folder-nav-title"><b>File nhập lẻ</b><span class="folder-nav-count">${standaloneCount}</span></div>
        <div class="folder-nav-sub">Tải trực tiếp từ máy tính</div>
      </div>
    </div>` : '';

  const emptyNote = !visibleAccounts.length && !unlinkedFolders.length
    ? `<div class="folder-empty" style="margin-top:8px">${state.videoPlatformFilter === 'all' ? 'Chưa có kênh nào. Vào <b>Tài khoản</b> để kết nối kênh.' : 'Chưa có kênh nào thuộc nền tảng này.'}</div>`
    : '';

  container.innerHTML = allItem + accountItems + unlinkedSection + standaloneItem + emptyNote;

  // Update header action buttons based on current selection
  const linkBtn = $('link-selected-channel-folder');
  const removeBtn = $('remove-selected-folder');
  const rescanBtn = $('rescan-all-folders');

  if (state.selectedFolderFilter.startsWith('account:')) {
    const accId = state.selectedFolderFilter.slice('account:'.length);
    const acc = state.accounts.find(a => a.id === accId);
    linkBtn.classList.remove('hidden');
    linkBtn.textContent = acc?.folder_path ? '🔗 Đổi thư mục' : '🔗 Liên kết thư mục';
    if (acc?.folder_path) {
      removeBtn.textContent = '✕ Xóa liên kết';
      removeBtn.classList.remove('hidden');
      rescanBtn.textContent = '↻ Quét kênh';
    } else {
      removeBtn.classList.add('hidden');
      rescanBtn.textContent = '↻ Quét thư viện';
    }
  } else if (state.selectedFolderFilter.startsWith('folder:')) {
    linkBtn.classList.add('hidden');
    removeBtn.textContent = '✕ Gỡ thư mục';
    removeBtn.classList.remove('hidden');
    rescanBtn.textContent = '↻ Quét thư mục';
  } else if (state.selectedFolderFilter === 'standalone' && standaloneCount > 0) {
    linkBtn.classList.add('hidden');
    removeBtn.textContent = '✕ Xóa tất cả file lẻ';
    removeBtn.classList.remove('hidden');
    rescanBtn.textContent = '↻ Quét thư viện';
  } else {
    linkBtn.classList.add('hidden');
    removeBtn.classList.add('hidden');
    rescanBtn.textContent = '↻ Quét thư viện';
  }

  container.querySelectorAll('[data-select-folder]').forEach(el => el.addEventListener('click', () => {
    state.selectedFolderFilter = el.dataset.selectFolder;
    renderVideoFolders();
    renderVideos();
  }));
}

$('library-cta-publish').addEventListener('click', () => showSection('publish'));
$('video-sort').addEventListener('change', () => {
  state.videoSort = $('video-sort').value;
  renderVideos();
});

$('open-videos-root').addEventListener('click', async () => {
  try {
    const res = await api('/api/channel-folders/open-root', { method: 'POST' });
    toast(`Đã mở thư mục: ${res.path}`);
  } catch (err) { toast(err.message, 'error'); }
});

$('toggle-add-folder').addEventListener('click', () => {
  $('folder-panel').classList.toggle('hidden');
  if (!$('folder-panel').classList.contains('hidden')) $('video-folder-path').focus();
});
$('close-add-folder').addEventListener('click', () => $('folder-panel').classList.add('hidden'));

$('link-selected-channel-folder').addEventListener('click', () => {
  if (!state.selectedFolderFilter.startsWith('account:')) return;
  const accId = state.selectedFolderFilter.slice('account:'.length);
  openChannelFolderModal(accId);
});

$('rescan-all-folders').addEventListener('click', async () => {
  let targetFolder = null;
  if (state.selectedFolderFilter.startsWith('account:')) {
    const acc = state.accounts.find(a => a.id === state.selectedFolderFilter.slice('account:'.length));
    targetFolder = accountVideoFolder(acc);
  } else if (state.selectedFolderFilter.startsWith('folder:')) {
    targetFolder = state.videoFolders.find(f => f.id === state.selectedFolderFilter.slice('folder:'.length));
  }
  const btn = $('rescan-all-folders');
  const prevLabel = btn.textContent;
  btn.disabled = true; btn.textContent = 'Đang quét...';
  try {
    if (targetFolder) {
      const res = await api(`/api/video-folders/${targetFolder.id}/scan`, { method: 'POST' });
      const clean = await api('/api/videos/cleanup', { method: 'POST' });
      const s = res.scan;
      const totalRemoved = s.removed + (clean.removed || 0);
      toast(`Đã quét xong: ${s.total} video (+${s.added} mới, ${s.updated} cập nhật${totalRemoved ? `, -${totalRemoved} đã dọn` : ''}).`);
    } else {
      let total = 0, added = 0, updated = 0, removed = 0;
      for (const f of state.videoFolders) {
        if (!f.exists) continue;
        const res = await api(`/api/video-folders/${f.id}/scan`, { method: 'POST' });
        total += res.scan.total; added += res.scan.added; updated += res.scan.updated; removed += res.scan.removed;
      }
      const clean = await api('/api/videos/cleanup', { method: 'POST' });
      removed += (clean.removed || 0);
      toast(`Đã quét thư viện: ${total} video (+${added} mới, ${updated} cập nhật${removed ? `, -${removed} không còn tồn tại đã dọn` : ''}).`);
    }
    await loadAll();
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = prevLabel; }
});

$('remove-selected-folder').addEventListener('click', async () => {
  if (state.selectedFolderFilter.startsWith('account:')) {
    const accId = state.selectedFolderFilter.slice('account:'.length);
    const acc = state.accounts.find(a => a.id === accId);
    if (!acc || !acc.folder_path) return;
    if (!confirm(`Xóa liên kết thư mục khỏi kênh "${acc.name}"? Thư mục và file video trên máy vẫn được giữ nguyên.`)) return;
    try {
      await api(`/api/accounts/${accId}/folder`, { method: 'DELETE' });
      toast(`Đã xóa liên kết thư mục khỏi kênh "${acc.name}".`);
      await loadAll();
    } catch (err) { toast(err.message, 'error'); }
    return;
  }
  if (state.selectedFolderFilter === 'standalone') {
    const standalone = state.videos.filter(v => !v.source_folder_id);
    if (!standalone.length) return;
    if (!confirm(`Xóa toàn bộ ${standalone.length} video nhập lẻ khỏi thư viện?`)) return;
    let deleted = 0;
    for (const v of standalone) {
      try {
        await api(`/api/videos/${v.id}`, { method: 'DELETE' });
        deleted++;
      } catch (err) { toast(`${v.filename}: ${err.message}`, 'error'); }
    }
    state.selectedFolderFilter = 'all';
    if (deleted) toast(`Đã xóa ${deleted} video nhập lẻ khỏi thư viện.`);
    await loadAll();
    return;
  }
  if (state.selectedFolderFilter.startsWith('folder:')) {
    const fId = state.selectedFolderFilter.slice('folder:'.length);
    const selected = state.videoFolders.find(f => f.id === fId);
    if (!selected) return;
    if (!confirm(`Gỡ thư mục "${selected.path}" khỏi thư viện? File gốc trên máy tính không bị xóa.`)) return;
    try {
      await api(`/api/video-folders/${selected.id}`, { method: 'DELETE' });
      state.selectedFolderFilter = 'all';
      toast('Đã gỡ thư mục khỏi thư viện.');
      await loadAll();
    } catch (err) { toast(err.message, 'error'); }
  }
});

$('browse-folder').addEventListener('click', async () => {
  const btn = $('browse-folder');
  btn.disabled = true; btn.textContent = 'Đang mở...';
  try {
    const res = await api('/api/video-folders/browse', { method: 'POST' });
    if (!res.cancelled && res.path) {
      $('video-folder-path').value = res.path;
      $('video-folder-path').focus();
    }
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = 'Chọn thư mục…'; }
});

$('folder-form').addEventListener('submit', async e => {
  e.preventDefault();
  const folderPath = $('video-folder-path').value.trim();
  if (!folderPath) return toast('Hãy nhập đường dẫn thư mục chứa video.', 'error');
  const btn = $('add-folder-submit');
  btn.disabled = true; btn.textContent = 'Đang quét...';
  try {
    const res = await api('/api/video-folders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: folderPath }),
    });
    const s = res.scan;
    $('video-folder-path').value = '';
    $('folder-panel').classList.add('hidden');
    toast(`Đã liên kết thư mục: ${s.total} video (+${s.added} mới, ${s.updated} cập nhật).`);
    await loadAll();
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = '＋ Thêm & Quét'; }
});

function setVideoViewMode(mode) {
  state.videoViewMode = mode === 'list' ? 'list' : 'grid';
  localStorage.setItem('shorts_video_view', state.videoViewMode);
  $('view-grid-btn').classList.toggle('active', state.videoViewMode === 'grid');
  $('view-list-btn').classList.toggle('active', state.videoViewMode === 'list');
  renderVideos();
}
$('view-grid-btn').addEventListener('click', () => setVideoViewMode('grid'));
$('view-list-btn').addEventListener('click', () => setVideoViewMode('list'));

document.querySelectorAll('[data-platform-filter]').forEach(btn => btn.addEventListener('click', () => {
  state.videoPlatformFilter = btn.dataset.platformFilter;
  document.querySelectorAll('[data-platform-filter]').forEach(el => el.classList.toggle('active', el === btn));
  renderVideoFolders();
  renderVideos();
}));

document.querySelectorAll('[data-status-filter]').forEach(btn => btn.addEventListener('click', () => {
  state.videoStatusFilter = btn.dataset.statusFilter;
  document.querySelectorAll('[data-status-filter]').forEach(el => el.classList.toggle('active', el === btn));
  renderVideos();
}));

function jumpToPublishVideo(videoId) {
  $('publish-video').value = videoId;
  updateSelectedVideo();
  showSection('publish');
  const video = state.videos.find(v => v.id === videoId);
  const sourceFolder = state.videoFolders.find(f => f.id === video?.source_folder_id);
  const linkedIds = new Set((sourceFolder?.linked_accounts || []).map(a => a.id));
  if (linkedIds.size) {
    document.querySelectorAll('[name="account-target"]').forEach(box => {
      box.checked = linkedIds.has(box.value);
    });
    updateTargetSummary();
  }
}

function openVideoDetail(videoId) {
  const v = state.videos.find(item => item.id === videoId);
  if (!v) return;
  state.detailVideoId = videoId;
  const pubIndex = buildVideoPublishIndex();
  const info = pubIndex.get(videoId);

  $('vd-title').textContent = v.title || v.filename;
  $('vd-meta').textContent = `${v.filename} · ${formatDuration(v.duration)} · ${v.width && v.height ? `${v.width}×${v.height}` : 'Chưa rõ độ phân giải'} · ${formatBytes(v.size_bytes)}`;

  const player = $('vd-player');
  player.src = `/api/videos/${v.id}/file`;

  const thumbs = v.thumbnail_files || [];
  $('vd-thumbs').innerHTML = thumbs.length
    ? thumbs.map((t, idx) => {
        const src = `/api/videos/${v.id}/thumbnail?filename=${encodeURIComponent(t.filename)}`;
        const label = `${thumbnailOrientationLabel(t.filename)}${idx === 0 ? ' (Mặc định)' : ''}`;
        return `<div class="vd-thumb-card"><img src="${src}" alt="${escapeHtml(t.filename)}"><small title="${escapeHtml(t.filename)}">${escapeHtml(label)} · ${escapeHtml(t.filename)}</small></div>`;
      }).join('')
    : '';

  const vfiles = v.video_files || [];
  $('vd-files').innerHTML = vfiles.length
    ? `<h4>File video trong thư mục (${vfiles.length})</h4><ul class="vd-list">${vfiles.map(f => `<li>${escapeHtml(f.filename)} (${formatBytes(f.size_bytes)})</li>`).join('')}</ul>`
    : '';

  const opts = v.title_options || [];
  $('vd-titles-box').innerHTML = opts.length
    ? `<h4>Tiêu đề từ publish.md (${opts.length})</h4><ul class="vd-list">${opts.map((t, i) => `<li><b>${i === 0 ? 'Main' : `Alt ${i}`}:</b> ${escapeHtml(t)}</li>`).join('')}</ul>`
    : '';

  $('vd-desc-box').innerHTML = v.description
    ? `<h4>Mô tả</h4><p>${escapeHtml(v.description)}</p>`
    : '';

  $('vd-tags-box').innerHTML = v.tags
    ? `<h4>Tags</h4><div class="video-tags">${v.tags.split(',').map(t => `<span>#${escapeHtml(t.trim().replace(/^#/, ''))}</span>`).join('')}</div>`
    : '';

  const jobs = info?.jobs || [];
  $('vd-history-box').innerHTML = jobs.length
    ? `<h4>Lịch sử đăng (${jobs.length})</h4>${jobs.map(j => {
        const targets = (j.targets || []).map(t => {
          const m = platformMeta[t.platform] || { label: t.platform };
          const link = t.result_url && t.result_url.startsWith('https://')
            ? ` <a class="target-open" href="${escapeHtml(t.result_url)}" target="_blank" rel="noopener noreferrer">Mở ↗</a>`
            : '';
          return `${m.label}: ${statusLabels[t.status] || t.status}${link}`;
        }).join(' · ');
        const when = j.publish_at ? `Hẹn YT: ${dateTime(j.publish_at)}` : dateTime(j.scheduled_at);
        return `<div class="vd-history-row"><span>${targets}</span><span class="muted">${when}</span></div>`;
      }).join('')}`
    : `<h4>Lịch sử đăng</h4><p class="muted">Video này chưa được đăng hoặc lên lịch.</p>`;

  $('vd-folder-box').innerHTML = v.folder_path
    ? `<h4>Đường dẫn thư mục</h4><p style="overflow-wrap:anywhere">${escapeHtml(v.folder_path)}</p>`
    : '';

  const activeAccId = activeSelectedAccountId();
  const hasPending = jobs.some(j => j.status === 'pending' && (j.targets || []).some(t => t.status === 'pending' && (!activeAccId || t.account_id === activeAccId)));
  const pubBtn = $('vd-publish-btn');
  if (pubBtn) {
    pubBtn.textContent = hasPending ? '✈ Đăng ngay & hủy lịch chờ' : '✈ Đăng ngay';
  }

  $('video-detail-modal').classList.remove('hidden');
}

function closeVideoDetail() {
  const player = $('vd-player');
  player.pause();
  player.removeAttribute('src');
  player.load();
  $('video-detail-modal').classList.add('hidden');
  state.detailVideoId = null;
}
$('vd-close').addEventListener('click', closeVideoDetail);
$('vd-close-btn').addEventListener('click', closeVideoDetail);
$('vd-delete-btn').addEventListener('click', async () => {
  const id = state.detailVideoId;
  if (!id) return;
  const video = state.videos.find(v => v.id === id);
  if (!confirm(`Xóa video "${video?.title || video?.filename || ''}" khỏi thư viện?`)) return;
  const btn = $('vd-delete-btn');
  btn.disabled = true; btn.textContent = 'Đang xóa...';
  try {
    await api(`/api/videos/${id}`, { method: 'DELETE' });
    closeVideoDetail();
    toast('Đã xóa video khỏi thư viện.');
    await loadAll();
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = '🗑 Xóa video'; }
});
$('vd-custom-publish-btn')?.addEventListener('click', () => {
  const id = state.detailVideoId;
  closeVideoDetail();
  if (id) jumpToPublishVideo(id);
});
$('vd-publish-btn').addEventListener('click', async () => {
  const id = state.detailVideoId;
  if (!id) return;
  const btn = $('vd-publish-btn');
  const origText = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Đang gửi đăng ngay...';
  try {
    const res = await api(`/api/videos/${id}/publish-now`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account_id: activeSelectedAccountId() }),
    });
    closeVideoDetail();
    toast(res.summary || 'Đã đưa video vào hàng đợi đăng ngay.');
    await loadAll();
    setTimeout(() => { if (document.visibilityState === 'visible') loadAll(); }, 2500);
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = origText;
  }
});

function renderVideoChannelChips(video) {
  const sourceFolder = state.videoFolders.find(f => f.id === video.source_folder_id);
  const linked = sourceFolder?.linked_accounts || [];
  if (!linked.length) return '';
  return `<div class="linked-channel-row">${linked.map(a => {
    const m = platformMeta[a.platform] || { short: a.platform.toUpperCase(), css: '' };
    return `<span class="linked-channel-chip ${m.css}">${m.short} · ${escapeHtml(a.name)}</span>`;
  }).join('')}</div>`;
}

function getFilteredVideos(pubIndex) {
  const query = ($('video-search').value || '').trim().toLowerCase();
  const sel = state.selectedFolderFilter;
  let allowedVideoIds = null;
  if (sel.startsWith('account:')) {
    const acc = state.accounts.find(a => a.id === sel.slice('account:'.length));
    allowedVideoIds = new Set(videosForAccount(acc).map(v => v.id));
  } else if (sel.startsWith('folder:')) {
    const fId = sel.slice('folder:'.length);
    allowedVideoIds = new Set(state.videos.filter(v => v.source_folder_id === fId).map(v => v.id));
  } else if (state.videoPlatformFilter !== 'all') {
    allowedVideoIds = new Set();
    for (const acc of state.accounts.filter(a => a.platform === state.videoPlatformFilter)) {
      for (const v of videosForAccount(acc)) allowedVideoIds.add(v.id);
    }
  }

  const videos = state.videos.filter(v => {
    if (sel === 'standalone' && v.source_folder_id) return false;
    if (allowedVideoIds !== null && !allowedVideoIds.has(v.id)) return false;
    if (state.videoStatusFilter !== 'all' && videoOverallStatus(pubIndex.get(v.id)) !== state.videoStatusFilter) return false;
    return (
      v.filename.toLowerCase().includes(query) ||
      (v.title || '').toLowerCase().includes(query) ||
      (v.description || '').toLowerCase().includes(query) ||
      (v.tags || '').toLowerCase().includes(query) ||
      (v.folder_path || '').toLowerCase().includes(query)
    );
  });

  if (state.videoSort === 'newest') {
    videos.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
  } else if (state.videoSort === 'title') {
    videos.sort((a, b) => String(a.title || a.filename).localeCompare(String(b.title || b.filename), 'vi'));
  } else if (state.videoSort === 'size') {
    videos.sort((a, b) => (b.size_bytes || 0) - (a.size_bytes || 0));
  }
  return videos;
}

function updateBatchBar() {
  // Keep only IDs that still exist in state.videos
  const validIds = new Set(state.videos.map(v => v.id));
  state.selectedVideoIds = state.selectedVideoIds.filter(id => validIds.has(id));
  const count = state.selectedVideoIds.length;
  const bar = $('batch-action-bar');
  bar.classList.toggle('hidden', count === 0);
  $('batch-selected-count').textContent = `Đã chọn ${count} video`;
  $('open-batch-publish').textContent = `✈ Đăng hàng loạt (${count}) →`;
}

function toggleVideoSelection(videoId) {
  const idx = state.selectedVideoIds.indexOf(videoId);
  if (idx >= 0) state.selectedVideoIds.splice(idx, 1);
  else state.selectedVideoIds.push(videoId);
  updateBatchBar();
  renderVideos();
}

$('retry-all-failed-btn')?.addEventListener('click', async () => {
  const btn = $('retry-all-failed-btn');
  const accountId = activeSelectedAccountId();
  btn.disabled = true;
  const origText = btn.textContent;
  btn.textContent = 'Đang xếp lịch...';
  try {
    const res = await api('/api/jobs/retry-failed', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account_id: accountId }),
    });
    toast(res.summary || `Đã xếp lịch lại ${res.count} video lỗi.`);
    await loadAll();
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = origText;
  }
});

$('batch-select-unpublished').addEventListener('click', () => {
  const pubIndex = buildVideoPublishIndex(activeSelectedAccountId());
  const visible = getFilteredVideos(pubIndex);
  const unpub = visible.filter(v => videoOverallStatus(pubIndex.get(v.id)) === 'unpublished');
  const pool = unpub.length ? unpub : visible;
  if (!pool.length) return toast('Không có video nào đang hiển thị để chọn.', 'error');
  state.selectedVideoIds = pool.map(v => v.id);
  updateBatchBar();
  renderVideos();
  toast(unpub.length ? `Đã chọn ${unpub.length} video chưa đăng theo thứ tự.` : `Đã chọn ${pool.length} video đang hiển thị.`);
});

$('batch-select-all').addEventListener('click', () => {
  const pubIndex = buildVideoPublishIndex(activeSelectedAccountId());
  const visible = getFilteredVideos(pubIndex);
  state.selectedVideoIds = visible.map(v => v.id);
  updateBatchBar();
  renderVideos();
});

$('batch-clear-selection').addEventListener('click', () => {
  state.selectedVideoIds = [];
  updateBatchBar();
  renderVideos();
});

function batchIntervalMinutes() {
  const val = Math.max(0, parseInt($('batch-interval-val').value || '0', 10) || 0);
  const unit = parseInt($('batch-interval-unit').value || '60', 10) || 60;
  return val * unit;
}

function renderBatchQueue() {
  const mode = document.querySelector('[name="batch-mode"]:checked')?.value || 'later';
  const startVal = $('batch-start-at').value;
  const startDate = startVal ? new Date(startVal) : null;
  const intervalMs = batchIntervalMinutes() * 60000;
  $('batch-queue-heading').textContent = `Thứ tự đăng (${state.batchQueue.length} video)`;
  $('batch-submit').textContent = `Xác nhận đăng ${state.batchQueue.length} video →`;
  $('batch-submit').disabled = state.batchQueue.length === 0;

  if (!state.batchQueue.length) {
    $('batch-queue-list').innerHTML = `<div class="empty-inline">Chưa có video nào trong danh sách.</div>`;
    return;
  }

  $('batch-queue-list').innerHTML = state.batchQueue.map((item, idx) => {
    const v = state.videos.find(x => x.id === item.video_id);
    if (!v) return '';
    const thumbUrl = `/api/videos/${v.id}/thumbnail`;
    const slotText = mode === 'now'
      ? `Đăng nối tiếp (#${idx + 1})`
      : (startDate && !Number.isNaN(startDate.getTime())
        ? `${mode === 'youtube' ? 'YT công khai' : 'Đăng lúc'}: ${dateTime(new Date(startDate.getTime() + idx * intervalMs).toISOString())}`
        : 'Chưa chọn giờ bắt đầu');
    const files = v.video_files || [];
    const fileSelect = files.length > 1
      ? `<select class="batch-file-select" data-batch-file="${idx}">${files.map(f => `<option value="${escapeHtml(f.filename)}" ${f.filename === item.video_filename ? 'selected' : ''}>${escapeHtml(f.filename)} (${formatBytes(f.size_bytes)})</option>`).join('')}</select>`
      : `<small>${escapeHtml(v.filename)}${v.language ? ` · ${v.language.toUpperCase()}` : ''}</small>`;
    return `
      <div class="batch-queue-item">
        <span class="batch-order-num">#${idx + 1}</span>
        ${v.has_thumbnail ? `<img class="batch-thumb" src="${thumbUrl}" alt="">` : `<div class="batch-thumb placeholder">▶</div>`}
        <div class="batch-item-info">
          <b title="${escapeHtml(v.title || v.filename)}">${escapeHtml(v.title || v.filename)}</b>
          ${fileSelect}
          <div class="batch-slot-time">${escapeHtml(slotText)}</div>
        </div>
        <div class="batch-item-controls">
          <button type="button" class="icon-mini" data-batch-up="${idx}" ${idx === 0 ? 'disabled' : ''} title="Đưa lên">↑</button>
          <button type="button" class="icon-mini" data-batch-down="${idx}" ${idx === state.batchQueue.length - 1 ? 'disabled' : ''} title="Đưa xuống">↓</button>
          <button type="button" class="icon-mini danger" data-batch-remove="${idx}" title="Bỏ khỏi danh sách">×</button>
        </div>
      </div>`;
  }).join('');

  $('batch-queue-list').querySelectorAll('[data-batch-up]').forEach(btn => btn.addEventListener('click', () => {
    const i = Number(btn.dataset.batchUp);
    if (i > 0) {
      [state.batchQueue[i - 1], state.batchQueue[i]] = [state.batchQueue[i], state.batchQueue[i - 1]];
      renderBatchQueue();
    }
  }));
  $('batch-queue-list').querySelectorAll('[data-batch-down]').forEach(btn => btn.addEventListener('click', () => {
    const i = Number(btn.dataset.batchDown);
    if (i < state.batchQueue.length - 1) {
      [state.batchQueue[i], state.batchQueue[i + 1]] = [state.batchQueue[i + 1], state.batchQueue[i]];
      renderBatchQueue();
    }
  }));
  $('batch-queue-list').querySelectorAll('[data-batch-remove]').forEach(btn => btn.addEventListener('click', () => {
    const i = Number(btn.dataset.batchRemove);
    state.batchQueue.splice(i, 1);
    renderBatchQueue();
  }));
  $('batch-queue-list').querySelectorAll('[data-batch-file]').forEach(sel => sel.addEventListener('change', () => {
    const i = Number(sel.dataset.batchFile);
    if (state.batchQueue[i]) state.batchQueue[i].video_filename = sel.value;
  }));
}

function openBatchPublishModal() {
  if (!state.selectedVideoIds.length) return toast('Hãy chọn ít nhất 1 video.', 'error');
  if (!state.accounts.length) return toast('Chưa có tài khoản đích. Hãy kết nối tài khoản trước.', 'error');

  state.batchQueue = state.selectedVideoIds.map(id => {
    const v = state.videos.find(x => x.id === id);
    return {
      video_id: id,
      video_filename: v?.video_files?.[0]?.filename || v?.filename || '',
      thumbnail_filename: v?.thumbnail_files?.[0]?.filename || '',
    };
  }).filter(item => state.videos.some(v => v.id === item.video_id));

  // Pre-select current channel if viewing a specific channel, else all linked accounts of first video
  const preselected = new Set();
  if (state.selectedFolderFilter.startsWith('account:')) {
    preselected.add(state.selectedFolderFilter.slice('account:'.length));
  } else {
    const firstVideo = state.videos.find(v => v.id === state.batchQueue[0]?.video_id);
    const srcFolder = state.videoFolders.find(f => f.id === firstVideo?.source_folder_id);
    for (const a of (srcFolder?.linked_accounts || [])) preselected.add(a.id);
  }

  $('batch-target-accounts').innerHTML = state.accounts.map(a => {
    const m = platformMeta[a.platform] || { icon: '•', short: a.platform.toUpperCase(), css: '' };
    const checked = preselected.has(a.id) ? 'checked' : '';
    const langTag = a.language ? ` · ${a.language.toUpperCase()}` : '';
    return `<label class="batch-account-choice"><input type="checkbox" name="batch-account" value="${a.id}" ${checked}><span class="card-channel-dot ${m.css}">${m.icon}</span><span><b>${escapeHtml(a.name)}</b><small>${m.label}${langTag}</small></span></label>`;
  }).join('');

  // Default mode: YouTube schedule if all preselected are YouTube, otherwise local schedule
  const selectedAccs = state.accounts.filter(a => preselected.has(a.id));
  const defaultMode = selectedAccs.length > 0 && selectedAccs.every(a => a.platform === 'youtube') ? 'youtube' : 'later';
  document.querySelector(`[name="batch-mode"][value="${defaultMode}"]`).checked = true;

  // Default start time: +1 hour from now
  const d = new Date(Date.now() + 60 * 60000);
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  $('batch-start-at').value = d.toISOString().slice(0, 16);
  $('batch-time-fields').classList.toggle('hidden', defaultMode === 'now');
  $('batch-start-label').textContent = defaultMode === 'youtube'
    ? 'Giờ công khai YouTube video #1 (giờ địa phương)'
    : 'Thời gian đăng video #1 (giờ địa phương)';

  renderBatchQueue();
  $('batch-publish-modal').classList.remove('hidden');
}

$('open-batch-publish').addEventListener('click', openBatchPublishModal);
$('batch-close').addEventListener('click', () => $('batch-publish-modal').classList.add('hidden'));
$('batch-cancel').addEventListener('click', () => $('batch-publish-modal').classList.add('hidden'));

function formatCountdown(ms) {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const hrs = Math.floor(totalSec / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  const pad = n => String(n).padStart(2, '0');
  return `${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
}

function updateAutoLoopCountdown() {
  const al = state.autoLoop || {};
  const btn = $('open-auto-loop');
  const label = $('auto-loop-btn-label');
  if (!btn || !label) return;
  btn.classList.toggle('active', Boolean(al.enabled));

  let modalCountdownText = '—';
  if (al.running) {
    label.textContent = 'Tự động: Đang quét...';
    btn.title = 'Auto-Loop đang quét thư mục và lập lịch video mới';
    modalCountdownText = 'Đang chạy...';
  } else if (al.enabled && al.next_run_at) {
    const targetMs = new Date(al.next_run_at).getTime();
    const diffMs = Number.isFinite(targetMs) ? targetMs - Date.now() : 0;
    if (diffMs > 0) {
      const cd = formatCountdown(diffMs);
      label.textContent = `Tự động: ${cd}`;
      btn.title = `Chu kỳ Auto-Loop tiếp theo lúc ${dateTime(al.next_run_at)} (nghỉ ${al.sleep_minutes || 120} phút/vòng)`;
      modalCountdownText = cd;
    } else {
      label.textContent = 'Tự động: Sắp chạy...';
      btn.title = 'Đang chuẩn bị chạy chu kỳ Auto-Loop tiếp theo';
      modalCountdownText = 'Sắp chạy...';
    }
  } else if (al.enabled) {
    label.textContent = `Tự động: BẬT (${al.sleep_minutes || 120}p)`;
    btn.title = `Auto-Loop đang bật (nghỉ ${al.sleep_minutes || 120} phút/vòng)`;
    modalCountdownText = 'Đang chờ...';
  } else {
    label.textContent = 'Tự động: TẮT';
    btn.title = 'Auto-Loop đang tắt · bấm để cấu hình';
    modalCountdownText = 'Đang tắt';
  }

  const modalEl = $('auto-loop-countdown');
  if (modalEl) modalEl.textContent = modalCountdownText;
}

let autoLoopCountdownTimer = null;
function renderAutoLoopBadge() {
  updateAutoLoopCountdown();
  if (!autoLoopCountdownTimer) {
    autoLoopCountdownTimer = setInterval(updateAutoLoopCountdown, 1000);
  }
}

function openAutoLoopModal() {
  const al = state.autoLoop || {};
  $('auto-loop-enabled').checked = Boolean(al.enabled);
  $('auto-loop-sleep').value = al.sleep_minutes || 120;
  $('auto-loop-status-box').innerHTML = `
    <div class="auto-status-top">
      <span><b>Trạng thái:</b> ${al.running ? 'Đang chạy quét & lập lịch...' : (al.enabled ? 'Đang BẬT (tự động lặp)' : 'Đang TẮT')}</span>
      <span class="auto-countdown-pill">⏳ Đếm ngược: <b id="auto-loop-countdown">—</b></span>
    </div>
    <div><b>Lần chạy gần nhất:</b> ${al.last_run_at ? dateTime(al.last_run_at) : 'Chưa chạy'} · <b>Lần chạy tiếp theo:</b> ${al.enabled && al.next_run_at ? dateTime(al.next_run_at) : '—'}</div>
    ${al.last_summary ? `<div class="auto-summary-line">${escapeHtml(al.last_summary)}</div>` : ''}`;
  updateAutoLoopCountdown();

  const list = $('auto-loop-channels');
  if (!state.accounts.length) {
    list.innerHTML = `<div class="empty-inline">Chưa có kênh nào được kết nối.</div>`;
  } else {
    list.innerHTML = state.accounts.map(acc => {
      const m = platformMeta[acc.platform] || { icon: '•', label: acc.platform, short: '', css: 'neutral' };
      const folderShort = acc.folder_path ? (acc.folder_path.split('/').filter(Boolean).pop() || acc.folder_path) : 'Chưa gắn thư mục';
      const langTag = acc.language ? ` · ${acc.language.toUpperCase()}` : '';
      const modeSelect = acc.platform === 'youtube'
        ? `<select class="auto-ch-mode" data-auto-mode="${acc.id}"><option value="youtube" ${acc.auto_mode === 'youtube' ? 'selected' : ''}>Lịch trên YouTube</option><option value="later" ${acc.auto_mode === 'later' ? 'selected' : ''}>Lịch cục bộ</option></select>`
        : `<span class="auto-ch-mode-fixed">Lịch cục bộ</span>`;
      return `
        <div class="auto-channel-row" data-auto-row="${acc.id}">
          <label class="auto-ch-check">
            <input type="checkbox" data-auto-enabled="${acc.id}" ${acc.auto_enabled ? 'checked' : ''}>
            <span class="card-channel-dot ${m.css}">${m.icon}</span>
            <span class="auto-ch-name"><b>${escapeHtml(acc.name)}</b><small>📁 ${escapeHtml(folderShort)}${langTag}</small></span>
          </label>
          <div class="auto-ch-controls">
            <label class="auto-interval-input"><input type="number" min="1" max="43200" value="${acc.auto_interval_minutes || 10}" data-auto-interval="${acc.id}"><span>phút/video</span></label>
            ${modeSelect}
          </div>
        </div>`;
    }).join('');
  }
  $('auto-loop-modal').classList.remove('hidden');
}

$('open-auto-loop').addEventListener('click', openAutoLoopModal);
$('auto-loop-close').addEventListener('click', () => $('auto-loop-modal').classList.add('hidden'));
$('auto-loop-cancel').addEventListener('click', () => $('auto-loop-modal').classList.add('hidden'));
document.querySelectorAll('[data-sleep-preset]').forEach(btn => btn.addEventListener('click', () => {
  $('auto-loop-sleep').value = btn.dataset.sleepPreset;
}));

function collectAutoLoopPayload() {
  const channels = [...document.querySelectorAll('[data-auto-row]')].map(row => {
    const id = row.dataset.autoRow;
    const enabledEl = row.querySelector(`[data-auto-enabled="${id}"]`);
    const intervalEl = row.querySelector(`[data-auto-interval="${id}"]`);
    const modeEl = row.querySelector(`[data-auto-mode="${id}"]`);
    return {
      account_id: id,
      auto_enabled: Boolean(enabledEl?.checked),
      auto_interval_minutes: Math.max(1, parseInt(intervalEl?.value || '10', 10) || 10),
      auto_mode: modeEl ? modeEl.value : 'later',
    };
  });
  return {
    enabled: $('auto-loop-enabled').checked,
    sleep_minutes: Math.max(1, parseInt($('auto-loop-sleep').value || '120', 10) || 120),
    channels,
  };
}

$('auto-loop-save').addEventListener('click', async () => {
  const btn = $('auto-loop-save');
  btn.disabled = true; btn.textContent = 'Đang lưu...';
  try {
    const updated = await api('/api/auto-loop', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(collectAutoLoopPayload()),
    });
    state.autoLoop = updated;
    renderAutoLoopBadge();
    $('auto-loop-modal').classList.add('hidden');
    toast(updated.enabled ? `Đã bật Auto-Loop (nghỉ ${updated.sleep_minutes} phút sau mỗi vòng).` : 'Đã lưu cấu hình Auto-Loop (đang TẮT).');
    await loadAll();
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = 'Lưu cấu hình'; }
});

$('auto-loop-run-now').addEventListener('click', async () => {
  const btn = $('auto-loop-run-now');
  btn.disabled = true; btn.textContent = 'Đang chạy...';
  try {
    // Save channel intervals first without forcing enabled on
    await api('/api/auto-loop', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(collectAutoLoopPayload()),
    });
    const res = await api('/api/auto-loop/run-now', { method: 'POST' });
    state.autoLoop = res.state;
    renderAutoLoopBadge();
    toast(res.state?.last_summary || 'Đã chạy xong 1 vòng Auto-Loop.');
    await loadAll();
    openAutoLoopModal();
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = '▶ Chạy ngay 1 vòng'; }
});
document.querySelectorAll('[name="batch-mode"]').forEach(el => el.addEventListener('change', () => {
  const mode = document.querySelector('[name="batch-mode"]:checked').value;
  $('batch-time-fields').classList.toggle('hidden', mode === 'now');
  $('batch-start-label').textContent = mode === 'youtube'
    ? 'Giờ công khai YouTube video #1 (giờ địa phương)'
    : 'Thời gian đăng video #1 (giờ địa phương)';
  renderBatchQueue();
}));
$('batch-start-at').addEventListener('input', renderBatchQueue);
$('batch-interval-val').addEventListener('input', renderBatchQueue);
$('batch-interval-unit').addEventListener('change', renderBatchQueue);
document.querySelectorAll('[data-batch-preset]').forEach(btn => btn.addEventListener('click', () => {
  const [val, unit] = btn.dataset.batchPreset.split(':');
  $('batch-interval-val').value = val;
  $('batch-interval-unit').value = unit;
  renderBatchQueue();
}));

$('batch-submit').addEventListener('click', async () => {
  if (!state.batchQueue.length) return toast('Danh sách video đang trống.', 'error');
  const account_ids = [...document.querySelectorAll('[name="batch-account"]:checked')].map(el => el.value);
  if (!account_ids.length) return toast('Hãy chọn ít nhất một kênh đích.', 'error');
  const mode = document.querySelector('[name="batch-mode"]:checked').value;
  if (mode === 'youtube') {
    const nonYt = account_ids.some(id => state.accounts.find(a => a.id === id)?.platform !== 'youtube');
    if (nonYt) return toast('Lên lịch trực tiếp trên YouTube chỉ áp dụng cho kênh YouTube. Với Facebook/TikTok hãy chọn Lên lịch cục bộ.', 'error');
  }
  const start_at = mode === 'now' ? null : $('batch-start-at').value;
  if (mode !== 'now' && !start_at) return toast('Hãy chọn thời gian bắt đầu.', 'error');
  if (mode !== 'now' && new Date(start_at).getTime() <= Date.now()) return toast('Thời gian bắt đầu phải ở tương lai.', 'error');

  const btn = $('batch-submit');
  btn.disabled = true; btn.textContent = 'Đang tạo lịch hàng loạt...';
  try {
    const res = await api('/api/jobs/batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        items: state.batchQueue,
        account_ids,
        mode,
        start_at,
        interval_minutes: batchIntervalMinutes(),
      }),
    });
    $('batch-publish-modal').classList.add('hidden');
    state.selectedVideoIds = [];
    state.batchQueue = [];
    updateBatchBar();
    toast(`Đã tạo thành công ${res.count} lịch đăng theo thứ tự.`);
    await loadAll();
    showSection('history');
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = `Xác nhận đăng ${state.batchQueue.length} video →`;
  }
});

function renderVideos() {
  $('view-grid-btn').classList.toggle('active', state.videoViewMode === 'grid');
  $('view-list-btn').classList.toggle('active', state.videoViewMode === 'list');
  updateBatchBar();
  const pubIndex = buildVideoPublishIndex(activeSelectedAccountId());
  const failedInView = [...pubIndex.values()].filter(info => videoOverallStatus(info) === 'failed').length;
  const retryAllBtn = $('retry-all-failed-btn');
  if (retryAllBtn) {
    retryAllBtn.classList.toggle('hidden', failedInView === 0);
    retryAllBtn.textContent = `↻ Xếp lại ${failedInView} lỗi`;
  }
  const query = ($('video-search').value || '').trim().toLowerCase();
  const videos = getFilteredVideos(pubIndex);
  const selectedSet = new Set(state.selectedVideoIds);

  const grid = $('video-grid');
  grid.className = state.videoViewMode === 'list' ? 'video-list' : 'video-grid-v2';

  if (!videos.length) {
    grid.innerHTML = `<div class="panel empty-state"><div class="empty-icon">▣</div><strong>${query || state.videoStatusFilter !== 'all' ? 'Không có video phù hợp bộ lọc' : 'Chưa có video'}</strong><span>${query || state.videoStatusFilter !== 'all' ? 'Thử đổi bộ lọc trạng thái hoặc từ khóa tìm kiếm.' : 'Thêm thư mục video hoặc nhập file lẻ vào thư viện.'}</span></div>`;
    return;
  }

  if (state.videoViewMode === 'list') {
    grid.innerHTML = videos.map(v => {
      const cardThumb = (v.thumbnail_files || []).find(t => thumbnailOrientationLabel(t.filename) === 'Ngang (H)');
      const cardThumbUrl = cardThumb
        ? `/api/videos/${v.id}/thumbnail?filename=${encodeURIComponent(cardThumb.filename)}`
        : `/api/videos/${v.id}/thumbnail`;
      const mediaEl = v.has_thumbnail
        ? `<img src="${cardThumbUrl}" alt="${escapeHtml(v.title || v.filename)}" loading="lazy">`
        : `<video src="/api/videos/${v.id}/file" muted playsinline preload="metadata"></video>`;
      const folderShort = v.folder_path ? v.folder_path.split('/').filter(Boolean).pop() : 'File nhập lẻ';
      const files = v.video_files || [];
      const filesTag = files.length > 1 ? ` · ${files.length} file` : '';
      const info = pubIndex.get(v.id);
      const statusHtml = renderVideoStatusBadges(info);
      const errHtml = (videoOverallStatus(info) === 'failed' && info?.failedError)
        ? `<div class="video-card-error" title="${escapeHtml(info.failedError)}">${escapeHtml(shortErrorLabel(info.failedError))}</div>`
        : '';
      const channelChips = renderVideoChannelChips(v);
      const isSelected = selectedSet.has(v.id);
      const orderIndex = isSelected ? state.selectedVideoIds.indexOf(v.id) + 1 : 0;
      return `
        <article class="video-row${isSelected ? ' selected' : ''}">
          <div class="video-row-thumb" data-detail-video="${v.id}">${mediaEl}<button type="button" class="select-check-btn${isSelected ? ' checked' : ''}" data-select-video="${v.id}" title="Chọn để đăng hàng loạt">${isSelected ? orderIndex : ''}</button></div>
          <div class="video-row-main">
            <b data-detail-video="${v.id}" title="${escapeHtml(v.title || v.filename)}">${escapeHtml(v.title || v.filename)}</b>
            <div class="video-row-sub">📁 ${escapeHtml(folderShort)} · ${escapeHtml(v.filename)}${filesTag}${v.has_publish_md ? ' · publish.md' : ''}</div>
            ${errHtml}
            ${channelChips}
          </div>
          <div class="video-row-meta">${formatDuration(v.duration)}<br>${formatBytes(v.size_bytes)}</div>
          <div class="video-row-status">${statusHtml}</div>
          <div class="video-card-actions">
            <button class="mini-button" type="button" data-detail-video="${v.id}">Chi tiết</button>
            <button class="mini-button" type="button" data-publish-video="${v.id}">Đăng →</button>
          </div>
        </article>`;
    }).join('');
  } else {
    grid.innerHTML = videos.map(v => {
      const info = pubIndex.get(v.id);
      const st = videoOverallStatus(info);
      const cardThumb = (v.thumbnail_files || []).find(t => thumbnailOrientationLabel(t.filename) === 'Ngang (H)');
      const cardThumbUrl = cardThumb
        ? `/api/videos/${v.id}/thumbnail?filename=${encodeURIComponent(cardThumb.filename)}`
        : `/api/videos/${v.id}/thumbnail`;
      const mediaEl = v.has_thumbnail
        ? `<img src="${cardThumbUrl}" alt="${escapeHtml(v.title || v.filename)}" loading="lazy">`
        : `<video src="/api/videos/${v.id}/file" muted playsinline preload="metadata"></video>`;
      const files = v.video_files || [];
      const multiBadge = files.length > 1 ? `<span class="multi-badge-v2">${files.length} video</span>` : '';
      const langBadge = v.language ? `<span class="lang-badge-v2 ${escapeHtml(v.language)}">${escapeHtml(v.language.toUpperCase())}</span>` : '';
      const statusHtml = renderVideoStatusBadges(info);
      const ext = (v.filename.split('.').pop() || 'MP4').toUpperCase();
      const metaText = `${v.width && v.height ? `${v.width} × ${v.height}` : 'Video'} · ${ext} · ${formatBytes(v.size_bytes)}`;
      const descHtml = v.description ? `<p class="video-card-desc" title="${escapeHtml(v.description)}">${escapeHtml(v.description)}</p>` : '';

      const rawTags = (v.tags || '').split(',').map(t => t.trim().replace(/^#/, '')).filter(Boolean);
      const shownTags = rawTags.slice(0, 2);
      const extraTags = rawTags.length - shownTags.length;
      const tagsHtml = shownTags.length
        ? `<div class="video-card-tags">${shownTags.map(t => `<span>#${escapeHtml(t)}</span>`).join('')}${extraTags > 0 ? `<span>+${extraTags}</span>` : ''}</div>`
        : '';

      const sourceFolder = state.videoFolders.find(f => f.id === v.source_folder_id);
      const linked = sourceFolder?.linked_accounts || [];
      const firstAcc = linked[0];
      const accMeta = firstAcc ? (platformMeta[firstAcc.platform] || { icon: '📁', css: 'neutral' }) : { icon: '📁', css: 'neutral' };
      const channelName = firstAcc
        ? (linked.length > 1 ? `${firstAcc.name} +${linked.length - 1}` : firstAcc.name)
        : (sourceFolder ? (sourceFolder.path.split('/').filter(Boolean).pop() || 'Thư mục') : 'File nhập lẻ');
      const folderShort = v.folder_path
        ? (v.language ? v.folder_path.split('/').filter(Boolean).slice(-2).join('/') : v.folder_path.split('/').filter(Boolean).pop())
        : '';

      let ctaHtml = '';
      if (st === 'published') {
        const watchBtn = info?.publishedUrl
          ? `<a class="card-btn card-btn-primary" href="${escapeHtml(info.publishedUrl)}" target="_blank" rel="noopener noreferrer">▶ Xem video</a>`
          : `<button class="card-btn card-btn-primary" type="button" data-publish-video="${v.id}">✈ Đăng thêm</button>`;
        ctaHtml = `<button class="card-btn card-btn-secondary" type="button" data-detail-video="${v.id}">👁 Chi tiết</button>${watchBtn}`;
      } else if (st === 'failed' && info?.failedJobId) {
        ctaHtml = `<button class="card-btn card-btn-secondary" type="button" data-retry-video-job="${info.failedJobId}">↻ Thử đăng lại</button><button class="card-btn card-btn-secondary" type="button" data-detail-video="${v.id}">👁 Chi tiết</button>`;
      } else if (st === 'scheduled') {
        ctaHtml = `<button class="card-btn card-btn-secondary" type="button" data-goto-history="1">◷ Chỉnh lịch</button><button class="card-btn card-btn-primary" type="button" data-publish-video="${v.id}">✈ Đăng ngay</button>`;
      } else {
        ctaHtml = `<button class="card-btn card-btn-secondary" type="button" data-detail-video="${v.id}">👁 Chi tiết</button><button class="card-btn card-btn-primary" type="button" data-publish-video="${v.id}">✈ Đăng ngay</button>`;
      }

      const isSelected = selectedSet.has(v.id);
      const orderIndex = isSelected ? state.selectedVideoIds.indexOf(v.id) + 1 : 0;
      return `
      <article class="video-card-v2${isSelected ? ' selected' : ''}">
        <div class="video-thumb-v2" data-detail-video="${v.id}">
          ${mediaEl}
          <div class="video-status-overlay">${statusHtml}</div>
          <span class="duration-badge">${formatDuration(v.duration)}</span>
          ${langBadge}${multiBadge}
        </div>
        <div class="video-card-body">
          <div class="video-card-title-row">
            <button type="button" class="select-inline-check${isSelected ? ' checked' : ''}" data-select-video="${v.id}" title="Chọn để đăng hàng loạt">${isSelected ? orderIndex : ''}</button>
            <b data-detail-video="${v.id}" title="${escapeHtml(v.title || v.filename)}">${escapeHtml(v.title || v.filename)}</b>
            <button class="card-more-btn" type="button" data-detail-video="${v.id}" title="Xem chi tiết">⋮</button>
          </div>
          <div class="video-card-meta">${metaText}</div>
          ${st === 'failed' && info?.failedError ? `<div class="video-card-error" title="${escapeHtml(info.failedError)}">${escapeHtml(shortErrorLabel(info.failedError))}</div>` : descHtml}
          ${tagsHtml}
          <div class="video-card-channel-row">
            <span class="card-channel-label" title="${escapeHtml(channelName)}">
              <i class="card-channel-dot ${accMeta.css}">${accMeta.icon}</i>
              <span>${escapeHtml(channelName)}</span>
            </span>
            <span class="card-folder-short" title="${escapeHtml(v.folder_path || v.filename)}">${escapeHtml(folderShort || v.filename)}</span>
          </div>
          <div class="video-card-cta-row">${ctaHtml}</div>
        </div>
      </article>`;
    }).join('');
  }

  grid.querySelectorAll('[data-select-video]').forEach(btn => btn.addEventListener('click', e => {
    e.stopPropagation();
    toggleVideoSelection(btn.dataset.selectVideo);
  }));
  grid.querySelectorAll('[data-detail-video]').forEach(el => el.addEventListener('click', () => {
    openVideoDetail(el.dataset.detailVideo);
  }));
  grid.querySelectorAll('[data-publish-video]').forEach(btn => btn.addEventListener('click', () => {
    jumpToPublishVideo(btn.dataset.publishVideo);
  }));
  grid.querySelectorAll('[data-goto-history]').forEach(btn => btn.addEventListener('click', () => {
    showSection('history');
  }));
  grid.querySelectorAll('[data-retry-video-job]').forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      await api(`/api/jobs/${btn.dataset.retryVideoJob}/retry`, { method: 'POST' });
      toast('Đã đưa video trở lại hàng đợi đăng.');
      await loadAll();
    } catch (err) { toast(err.message, 'error'); }
    finally { btn.disabled = false; }
  }));
}
$('video-search').addEventListener('input', renderVideos);
$('open-upload').addEventListener('click', () => $('upload-panel').classList.add('open'));
$('close-upload').addEventListener('click', () => $('upload-panel').classList.remove('open'));
$('upload-form').addEventListener('submit', async e => {
  e.preventDefault(); const file = $('video-file').files[0];
  if (!file) return toast('Hãy chọn một video.', 'error');
  const data = new FormData(); data.append('file', file); data.append('title', $('video-title').value); data.append('description', $('video-description').value); data.append('tags', $('video-tags').value);
  const button = $('upload-submit'); button.disabled = true; button.textContent = 'Đang nhập video...';
  try {
    await api('/api/videos', { method:'POST', body:data });
    $('upload-form').reset(); $('upload-panel').classList.remove('open');
    toast('Đã thêm video vào thư viện.'); await loadAll(); showSection('videos');
  } catch (err) { toast(err.message, 'error'); }
  finally { button.disabled = false; button.textContent = 'Tải vào thư viện'; }
});

function accountFields(platform) {
  const fields = {
    tiktok: [
      ['open_id','TikTok Open ID','text','required'],
      ['access_token','TikTok User Access Token','password','required'],
      ['refresh_token','Refresh Token (khuyến nghị)','password',''],
      ['client_key','TikTok Client Key (dùng refresh)','text',''],
      ['client_secret','TikTok Client Secret (dùng refresh)','password',''],
    ],
    facebook: [
      ['page_id','Facebook Page ID','text','required'],
      ['page_access_token','Page Access Token','password','required'],
      ['api_version','Graph API Version','text',''],
    ]
  };
  return fields[platform].map(([name,label,type,required]) => {
    const req = required === 'required' ? 'required' : '';
    const placeholder = name === 'api_version' ? 'v27.0' : '';
    return `<label class="field"><span>${label}</span><input name="${name}" type="${type}" ${req} placeholder="${placeholder}" autocomplete="off"></label>`;
  }).join('');
}
function credentialHelp(platform) {
  const help = {
    tiktok: `MVP sử dụng quyền <code>video.upload</code> để chuyển video vào Inbox. Cần TikTok Developer App có Content Posting API và người dùng đã cấp quyền. Access Token hết hạn; nhập Refresh Token + Client Key/Secret để bật tự làm mới token.`,
    facebook: `Dùng Meta Developer App và Page Access Token cho Page bạn quản lý. Cần các quyền phù hợp, thường gồm <code>pages_show_list</code>, <code>pages_read_engagement</code>, <code>pages_manage_posts</code>. Công cụ đăng lên Facebook Page, không đăng lên profile cá nhân.`
  };
  return help[platform];
}
function refreshAccountForm() {
  const platform = $('account-platform').value;
  $('account-fields').innerHTML = `<div class="account-fields">${accountFields(platform)}</div>`;
  $('credential-help').innerHTML = credentialHelp(platform);
}
function openAccountForm() {
  $('account-form-panel').classList.add('open');
  refreshAccountForm();
  $('account-name').focus();
}
$('account-platform').addEventListener('change', refreshAccountForm);
$('open-account').addEventListener('click', openAccountForm);
function oauthPayload(extra = {}) {
  const payload = { ...extra };
  const clientId = $('yt-client-id').value.trim();
  const clientSecret = $('yt-client-secret').value.trim();
  if (clientId || clientSecret) {
    payload.client_id = clientId;
    payload.client_secret = clientSecret;
    payload.client_type = $('yt-client-type').value;
    payload.privacy_status = $('yt-privacy').value;
  }
  return payload;
}
function openYouTubeOAuthPanel() {
  state.oauthPanelOpen = true;
  $('youtube-oauth-panel').classList.remove('hidden');
  $('yt-client-id').focus();
}
async function startYouTubeOAuth(extra = {}) {
  const origin = 'http://127.0.0.1:8765';
  if (location.origin !== origin) {
    location.assign(`${origin}/#accounts`);
    return;
  }
  const button = $('open-youtube-oauth');
  button.disabled = true;
  try {
    const { authorization_url } = await api('/api/accounts/youtube/oauth/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(oauthPayload(extra)),
    });
    location.assign(authorization_url);
  } catch (error) {
    const message = String(error.message || '');
    if (message.includes('Client ID') || message.includes('YOUTUBE_CLIENT_ID') || message.includes('OAuth')) {
      openYouTubeOAuthPanel();
    }
    toast(message, 'error');
  } finally {
    button.disabled = false;
  }
}
$('open-youtube-oauth').addEventListener('click', () => startYouTubeOAuth());
$('toggle-youtube-oauth').addEventListener('click', () => {
  state.oauthPanelOpen = $('youtube-oauth-panel').classList.contains('hidden');
  $('youtube-oauth-panel').classList.toggle('hidden', !state.oauthPanelOpen);
  if (state.oauthPanelOpen) $('yt-client-id').focus();
});
$('close-youtube-oauth').addEventListener('click', () => {
  state.oauthPanelOpen = false;
  $('youtube-oauth-panel').classList.add('hidden');
});
$('youtube-oauth-form').addEventListener('submit', event => {
  event.preventDefault();
  startYouTubeOAuth();
});
$('youtube-retry').addEventListener('click', () => {
  startYouTubeOAuth({ login_hint: state.previewOwnerEmail });
});
function updateOAuthRedirectHint() {
  const isWeb = $('yt-client-type').value === 'web';
  const uri = isWeb
    ? 'http://127.0.0.1:8765/api/accounts/youtube/oauth/callback'
    : 'http://127.0.0.1:8765';
  const hint = $('oauth-redirect-hint');
  hint.dataset.uri = uri;
  hint.textContent = `Redirect URI: ${uri} · bấm để sao chép`;
}
$('yt-client-type').addEventListener('change', updateOAuthRedirectHint);
$('oauth-redirect-hint').addEventListener('click', async (event) => {
  event.preventDefault();
  const uri = $('oauth-redirect-hint').dataset.uri;
  if (!uri) return;
  try {
    await navigator.clipboard.writeText(uri);
    toast('Đã sao chép redirect URI.');
  } catch {
    toast(uri);
  }
});
updateOAuthRedirectHint();

function fbOauthPayload() {
  const payload = {};
  const appId = $('fb-app-id').value.trim();
  const appSecret = $('fb-app-secret').value.trim();
  if (appId || appSecret) {
    payload.app_id = appId;
    payload.app_secret = appSecret;
    payload.api_version = $('fb-api-version').value.trim() || 'v27.0';
  }
  return payload;
}
function openFacebookOAuthPanel() {
  state.fbOauthPanelOpen = true;
  $('facebook-oauth-panel').classList.remove('hidden');
  $('fb-app-id').focus();
}
async function startFacebookOAuth() {
  const origin = 'http://127.0.0.1:8765';
  if (location.origin !== origin) {
    location.assign(`${origin}/#accounts`);
    return;
  }
  const button = $('open-facebook-oauth');
  button.disabled = true;
  try {
    const { authorization_url } = await api('/api/accounts/facebook/oauth/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(fbOauthPayload()),
    });
    location.assign(authorization_url);
  } catch (error) {
    const message = String(error.message || '');
    if (message.includes('App ID') || message.includes('FACEBOOK_APP_ID') || message.includes('OAuth')) {
      openFacebookOAuthPanel();
    }
    toast(message, 'error');
  } finally {
    button.disabled = false;
  }
}
$('open-facebook-oauth').addEventListener('click', () => startFacebookOAuth());
$('toggle-facebook-oauth').addEventListener('click', () => {
  state.fbOauthPanelOpen = $('facebook-oauth-panel').classList.contains('hidden');
  $('facebook-oauth-panel').classList.toggle('hidden', !state.fbOauthPanelOpen);
  if (state.fbOauthPanelOpen) $('fb-app-id').focus();
});
$('close-facebook-oauth').addEventListener('click', () => {
  state.fbOauthPanelOpen = false;
  $('facebook-oauth-panel').classList.add('hidden');
});
$('facebook-oauth-form').addEventListener('submit', event => {
  event.preventDefault();
  startFacebookOAuth();
});
$('fb-oauth-redirect-hint').addEventListener('click', async event => {
  event.preventDefault();
  const uri = $('fb-oauth-redirect-hint').dataset.uri || 'https://localhost:8766/api/accounts/facebook/oauth/callback';
  try {
    await navigator.clipboard.writeText(uri);
    toast('Đã sao chép Facebook Redirect URI.');
  } catch {
    toast(uri);
  }
});
$('close-facebook-picker').addEventListener('click', () => $('facebook-page-picker').classList.add('hidden'));
$('fb-select-all-pages').addEventListener('click', () => {
  const boxes = [...document.querySelectorAll('[name="fb-page-choice"]')];
  const allChecked = boxes.length > 0 && boxes.every(b => b.checked);
  boxes.forEach(b => { b.checked = !allChecked; });
});
$('fb-connect-selected').addEventListener('click', async () => {
  const page_ids = [...document.querySelectorAll('[name="fb-page-choice"]:checked')].map(el => el.value);
  if (!page_ids.length) return toast('Hãy chọn ít nhất một Facebook Page.', 'error');
  const btn = $('fb-connect-selected');
  btn.disabled = true; btn.textContent = 'Đang kết nối...';
  try {
    const res = await api('/api/accounts/facebook/oauth/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ page_ids }),
    });
    $('facebook-page-picker').classList.add('hidden');
    toast(`Đã kết nối ${res.connected.length} Facebook Page.`);
    await loadAll();
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = false; btn.textContent = 'Kết nối các Page đã chọn';
  }
});
$('close-account').addEventListener('click', () => $('account-form-panel').classList.remove('open'));
$('account-form').addEventListener('submit', async e => {
  e.preventDefault(); const platform = $('account-platform').value;
  const form = e.currentTarget;
  const formData = new FormData(form); const settings = {};
  for (const [key, value] of formData.entries()) { if (!['platform','name'].includes(key) && String(value).trim()) settings[key] = String(value).trim(); }
  if (platform === 'facebook' && !settings.api_version) settings.api_version = 'v27.0';
  const payload = { platform, name:$('account-name').value.trim(), external_id: settings.page_id || settings.open_id || '', settings };
  const button = $('account-submit');
  button.disabled = true;
  button.textContent = 'Đang lưu…';
  try {
    await api('/api/accounts', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload) });
    form.reset(); $('account-form-panel').classList.remove('open'); toast('Đã lưu tài khoản.'); await loadAll();
    refreshAccountForm();
  } catch (err) { toast(err.message, 'error'); }
  finally {
    button.disabled = false;
    button.textContent = 'Lưu tài khoản';
  }
});

function groupAccounts(accounts) {
  const groups = new Map();
  for (const account of accounts) {
    const isYoutube = account.platform === 'youtube';
    const key = isYoutube
      ? `yt:${account.google_sub || account.google_email || 'unknown'}`
      : `platform:${account.platform}`;
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        kind: account.platform,
        label: isYoutube
          ? (account.google_email || 'Tài khoản Google chưa xác định')
          : platformMeta[account.platform].label,
        email: isYoutube ? (account.google_email || '') : '',
        accounts: [],
      });
    }
    groups.get(key).accounts.push(account);
  }
  const order = { youtube: 0, tiktok: 1, facebook: 2 };
  return [...groups.values()].sort(
    (a, b) => (order[a.kind] ?? 9) - (order[b.kind] ?? 9) || a.label.localeCompare(b.label)
  );
}
function privacyLabel(settings) {
  return { private: 'Private', unlisted: 'Unlisted', public: 'Public' }[settings?.privacy_status] || 'Chưa đặt';
}
function accountCard(a) {
  const meta = platformMeta[a.platform];
  const channelLink = a.platform === 'youtube' && a.external_id
    ? `<a class="mini-button" href="https://www.youtube.com/channel/${encodeURIComponent(a.external_id)}" target="_blank" rel="noopener noreferrer">Mở kênh</a>`
    : (a.platform === 'facebook' && a.external_id
      ? `<a class="mini-button" href="https://www.facebook.com/${encodeURIComponent(a.external_id)}" target="_blank" rel="noopener noreferrer">Mở Page</a>`
      : '');
  const privacy = a.platform === 'youtube'
    ? `<span class="channel-privacy">${escapeHtml(privacyLabel(a.settings))}</span>`
    : '';
  const settings = `<button class="mini-button" data-settings-account="${a.id}">⚙ Cài đặt</button>`;
  const reconnect = a.platform === 'youtube'
    ? `<button class="mini-button" data-reconnect-account="${a.id}">↻ Kết nối lại</button>`
    : (a.platform === 'facebook'
      ? `<button class="mini-button" data-reconnect-fb="${a.id}">↻ Kết nối lại</button>`
      : '');
  const folderLabel = a.folder_path
    ? `<div class="account-folder-line" title="${escapeHtml(a.folder_path)}">📁 ${escapeHtml(a.folder_path.split('/').slice(-2).join('/'))}${a.folder_exists ? '' : ' (chưa tồn tại)'}</div>`
    : `<div class="account-folder-line">📁 Chưa gắn thư mục</div>`;
  return `<article class="account-card"><div class="account-card-head"><div class="platform-logo ${meta.css}">${meta.icon}</div><span class="muted"><i class="status-dot"></i> ${privacy || meta.short}</span></div><h4><span class="platform-tag ${meta.css}">${meta.short}</span> ${escapeHtml(a.name)}</h4><p>${meta.label}${a.external_id ? ` · ${escapeHtml(a.external_id)}` : ''}</p>${folderLabel}<div class="account-actions"><button class="mini-button" data-folder-account="${a.id}">📁 Thư mục</button>${channelLink}${settings}<button class="mini-button" data-test-account="${a.id}">Kiểm tra</button>${reconnect}<button class="mini-button danger" data-disable-account="${a.id}">Ngắt kết nối</button></div></article>`;
}
function openChannelSettings(accountId) {
  const account = state.accounts.find(a => a.id === accountId);
  if (!account) return;
  state.settingsAccountId = accountId;
  const meta = platformMeta[account.platform] || { label: account.platform, short: '' };
  $('channel-settings-name').textContent = `${meta.label}${account.google_email ? ` · ${account.google_email}` : ''}${account.external_id ? ` · ${account.external_id}` : ''}`;
  $('channel-display-name').value = account.name || '';
  $('channel-language').value = account.language || '';
  const isYt = account.platform === 'youtube';
  const isFb = account.platform === 'facebook';
  $('channel-privacy-field').classList.toggle('hidden', !isYt);
  $('channel-category-field').classList.toggle('hidden', !isYt);
  $('channel-notify-field').classList.toggle('hidden', !isYt);
  $('channel-fb-version-field').classList.toggle('hidden', !isFb);
  if (isYt) {
    $('channel-privacy').value = account.settings?.privacy_status || 'private';
    $('channel-category').value = account.settings?.category_id || '22';
    $('channel-notify').checked = Boolean(account.settings?.notify_subscribers);
  }
  if (isFb) {
    $('channel-fb-version').value = account.settings?.api_version || 'v27.0';
  }
  $('channel-settings-modal').classList.remove('hidden');
  $('channel-display-name').focus();
}
function renderAccounts() {
  if (!state.accounts.length) {
    $('account-groups').innerHTML = `<div class="empty-state"><div class="empty-icon">◎</div><strong>Chưa kết nối tài khoản</strong><span>Thêm YouTube, TikTok hoặc Facebook Page để bắt đầu.</span></div>`; return;
  }
  $('account-groups').innerHTML = groupAccounts(state.accounts).map(group => {
    const meta = platformMeta[group.kind];
    const addButton = group.kind === 'youtube' && group.email
      ? `<button class="mini-button" data-add-channel="${escapeHtml(group.email)}">＋ Thêm kênh</button>` : '';
    const hint = group.kind === 'youtube' && !group.email
      ? `<span class="group-hint">Kết nối lại để nhận diện tài khoản Google</span>` : '';
    return `<section class="account-group"><div class="account-group-head"><div class="group-title"><span class="platform-logo ${meta.css}">${meta.icon}</span><div><h4>${escapeHtml(group.label)}</h4><small>${group.accounts.length} kênh · ${meta.label}</small>${hint}</div></div><div class="group-actions">${addButton}</div></div><div class="account-grid">${group.accounts.map(accountCard).join('')}</div></section>`;
  }).join('');
  document.querySelectorAll('[data-test-account]').forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true; btn.textContent = 'Đang kiểm tra...';
    try { const result = await api(`/api/accounts/${btn.dataset.testAccount}/test`, {method:'POST'}); toast(result.remote_verified ? `Kết nối thành công: ${result.identity}` : `Thông tin đã lưu (chưa xác thực qua API): ${result.identity}`, result.remote_verified ? 'success' : ''); }
    catch (err) { toast(err.message, 'error'); }
    finally { btn.disabled = false; btn.textContent = 'Kiểm tra'; }
  }));
  document.querySelectorAll('[data-disable-account]').forEach(btn => btn.addEventListener('click', () => {
    openDisconnectModal(btn.dataset.disableAccount);
  }));
  document.querySelectorAll('[data-folder-account]').forEach(btn => btn.addEventListener('click', () => {
    openChannelFolderModal(btn.dataset.folderAccount);
  }));
  document.querySelectorAll('[data-settings-account]').forEach(btn => btn.addEventListener('click', () => {
    openChannelSettings(btn.dataset.settingsAccount);
  }));
  document.querySelectorAll('[data-reconnect-account]').forEach(btn => btn.addEventListener('click', () => {
    const account = state.accounts.find(a => a.id === btn.dataset.reconnectAccount);
    startYouTubeOAuth({ login_hint: account?.google_email || '' });
  }));
  document.querySelectorAll('[data-reconnect-fb]').forEach(btn => btn.addEventListener('click', () => {
    startFacebookOAuth();
  }));
  document.querySelectorAll('[data-add-channel]').forEach(btn => btn.addEventListener('click', () => {
    startYouTubeOAuth({ login_hint: btn.dataset.addChannel });
  }));
}
$('channel-settings-cancel').addEventListener('click', () => $('channel-settings-modal').classList.add('hidden'));

function openChannelFolderModal(accountId) {
  const account = state.accounts.find(a => a.id === accountId);
  if (!account) return;
  state.folderAccountId = accountId;
  $('channel-folder-account-name').textContent = `${account.name} (${platformMeta[account.platform]?.label || account.platform})`;
  const select = $('channel-folder-select');
  select.innerHTML = `<option value="">— Chọn thư mục có sẵn trong videos/ —</option>` + state.channelFolders.map(f => {
    const linked = (f.linked_accounts || []).map(x => x.name).join(', ');
    const suffix = linked ? ` · Đang gắn: ${linked}` : ' · Chưa gắn kênh';
    return `<option value="${escapeHtml(f.path)}">${escapeHtml(f.name)} (${f.video_count} video${suffix})</option>`;
  }).join('');
  if (state.channelFolders.some(f => f.path === account.folder_path)) {
    select.value = account.folder_path;
  } else {
    select.value = '';
  }
  $('channel-folder-new-name').value = '';
  $('channel-folder-custom-path').value = account.folder_path || '';
  $('channel-folder-modal').classList.remove('hidden');
}
$('channel-folder-select').addEventListener('change', () => {
  if ($('channel-folder-select').value) {
    $('channel-folder-custom-path').value = $('channel-folder-select').value;
    $('channel-folder-new-name').value = '';
  }
});
$('channel-folder-new-name').addEventListener('input', () => {
  if ($('channel-folder-new-name').value.trim()) {
    $('channel-folder-select').value = '';
  }
});
$('channel-folder-browse').addEventListener('click', async () => {
  try {
    const res = await api('/api/video-folders/browse', { method: 'POST' });
    if (!res.cancelled && res.path) {
      $('channel-folder-custom-path').value = res.path;
      $('channel-folder-select').value = '';
      $('channel-folder-new-name').value = '';
    }
  } catch (err) { toast(err.message, 'error'); }
});
$('channel-folder-open-finder').addEventListener('click', async () => {
  if (!state.folderAccountId) return;
  try {
    await api(`/api/accounts/${state.folderAccountId}/open-folder`, { method: 'POST' });
    toast('Đã mở thư mục kênh trong Finder.');
  } catch (err) { toast(err.message, 'error'); }
});
$('channel-folder-cancel').addEventListener('click', () => $('channel-folder-modal').classList.add('hidden'));
$('channel-folder-save').addEventListener('click', async () => {
  if (!state.folderAccountId) return;
  const folder_name = $('channel-folder-new-name').value.trim();
  const path = $('channel-folder-custom-path').value.trim() || $('channel-folder-select').value.trim();
  if (!folder_name && !path) return toast('Hãy chọn thư mục có sẵn, nhập tên mới hoặc chọn đường dẫn.', 'error');
  const btn = $('channel-folder-save');
  btn.disabled = true; btn.textContent = 'Đang lưu...';
  try {
    await api(`/api/accounts/${state.folderAccountId}/folder`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(folder_name ? { folder_name } : { path }),
    });
    $('channel-folder-modal').classList.add('hidden');
    toast('Đã liên kết thư mục với kênh và quét video.');
    await loadAll();
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = 'Liên kết & Quét'; }
});

function openDisconnectModal(accountId) {
  const account = state.accounts.find(a => a.id === accountId);
  if (!account) return;
  state.disconnectAccountId = accountId;
  $('disconnect-account-text').textContent = account.folder_path
    ? `Ngắt kết nối kênh "${account.name}"? Thư mục hiện tại (${account.folder_path}) sẽ được giữ nguyên nếu bạn không tích ô bên dưới — sau này kết nối lại kênh bạn có thể gắn lại thư mục này.`
    : `Ngắt kết nối kênh "${account.name}"? Lịch sử đăng cũ vẫn được giữ nguyên.`;
  const wrap = $('disconnect-delete-folder-wrap');
  const checkbox = $('disconnect-delete-folder');
  checkbox.checked = false;
  if (account.folder_deletable && account.folder_exists) {
    $('disconnect-delete-folder-label').textContent = `Xóa luôn thư mục "${account.folder_path.split('/').pop()}" trong videos/ trên đĩa (không thể hoàn tác)`;
    wrap.classList.remove('hidden');
  } else {
    wrap.classList.add('hidden');
  }
  $('disconnect-account-modal').classList.remove('hidden');
}
$('disconnect-cancel').addEventListener('click', () => $('disconnect-account-modal').classList.add('hidden'));
$('disconnect-confirm').addEventListener('click', async () => {
  if (!state.disconnectAccountId) return;
  const deleteFolder = $('disconnect-delete-folder').checked;
  const btn = $('disconnect-confirm');
  btn.disabled = true; btn.textContent = 'Đang xử lý...';
  try {
    const res = await api(`/api/accounts/${state.disconnectAccountId}?delete_folder=${deleteFolder ? 'true' : 'false'}`, { method: 'DELETE' });
    $('disconnect-account-modal').classList.add('hidden');
    if (res.folder_deleted) {
      toast('Đã ngắt kết nối kênh và xóa thư mục video.');
    } else if (res.folder_kept_reason) {
      toast(`Đã ngắt kết nối kênh. ${res.folder_kept_reason}`);
    } else {
      toast('Đã ngắt kết nối kênh (thư mục video vẫn được giữ lại).');
    }
    await loadAll();
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = 'Ngắt kết nối'; }
});
$('channel-settings-save').addEventListener('click', async () => {
  const accountId = state.settingsAccountId;
  if (!accountId) return;
  const account = state.accounts.find(a => a.id === accountId);
  const name = $('channel-display-name').value.trim();
  if (!name) return toast('Tên hiển thị kênh không được để trống.', 'error');
  const payload = { name, language: $('channel-language').value };
  if (account?.platform === 'youtube') {
    payload.privacy_status = $('channel-privacy').value;
    payload.category_id = $('channel-category').value.trim();
    payload.notify_subscribers = $('channel-notify').checked;
  } else if (account?.platform === 'facebook') {
    payload.api_version = $('channel-fb-version').value.trim() || 'v27.0';
  }
  const button = $('channel-settings-save');
  button.disabled = true; button.textContent = 'Đang lưu...';
  try {
    await api(`/api/accounts/${accountId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    $('channel-settings-modal').classList.add('hidden');
    toast('Đã lưu cài đặt kênh.');
    await loadAll();
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    button.disabled = false; button.textContent = 'Lưu cài đặt';
  }
});

function renderVideoSelect() {
  const select = $('publish-video'); const current = select.value;
  select.innerHTML = `<option value="">Chọn video trong thư viện</option>` + state.videos.map(v => `<option value="${v.id}">${escapeHtml(v.title || v.filename)}</option>`).join('');
  if (state.videos.some(v => v.id === current)) select.value = current;
  updateSelectedVideo();
}
let lastSelectedVideoId = '';
let selectedThumbnailFilename = '';
const autoFilledMetadata = { title: '', description: '', tags: '' };
$('publish-video').addEventListener('change', updateSelectedVideo);
$('publish-title').addEventListener('input', syncTitleOptionHighlight);

function syncTitleOptionHighlight() {
  const current = $('publish-title').value.trim();
  document.querySelectorAll('[data-title-option]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.titleOption === current);
  });
}

function renderTitleOptions(video) {
  const wrap = $('title-options-wrap');
  const options = video?.title_options || [];
  if (options.length <= 1) {
    wrap.innerHTML = '';
    wrap.classList.add('hidden');
    return;
  }
  wrap.classList.remove('hidden');
  wrap.innerHTML = options.map((opt, idx) => {
    const tag = idx === 0 ? 'Main' : `Alt ${idx}`;
    return `<button type="button" class="title-pill" data-title-option="${escapeHtml(opt)}"><b>${tag}</b><span>${escapeHtml(opt)}</span></button>`;
  }).join('');
  wrap.querySelectorAll('[data-title-option]').forEach(btn => btn.addEventListener('click', () => {
    $('publish-title').value = btn.dataset.titleOption;
    autoFilledMetadata.title = btn.dataset.titleOption;
    syncTitleOptionHighlight();
  }));
  syncTitleOptionHighlight();
}

function thumbnailOrientationLabel(filename) {
  const stem = (filename || '').replace(/\.[^.]+$/, '').toLowerCase();
  if (/(?:^|[_\-\s])(?:h|ngang)$/.test(stem) || stem.includes('horizontal') || stem.includes('landscape')) return 'Ngang (H)';
  if (/(?:^|[_\-\s])(?:v|doc)$/.test(stem) || stem.includes('vertical') || stem.includes('portrait')) return 'Dọc (V)';
  return 'Ảnh bìa';
}

function renderThumbnailPicker(video) {
  const field = $('thumbnail-picker-field');
  const container = $('thumbnail-options');
  const thumbs = video?.thumbnail_files || [];
  if (thumbs.length <= 1) {
    selectedThumbnailFilename = thumbs[0]?.filename || '';
    container.innerHTML = '';
    field.classList.add('hidden');
    return;
  }
  if (!thumbs.some(t => t.filename === selectedThumbnailFilename)) {
    selectedThumbnailFilename = thumbs[0].filename;
  }
  field.classList.remove('hidden');
  container.innerHTML = thumbs.map((t, idx) => {
    const checked = t.filename === selectedThumbnailFilename ? 'checked' : '';
    const orient = thumbnailOrientationLabel(t.filename);
    const badge = idx === 0 ? `${orient} · Mặc định` : orient;
    const src = `/api/videos/${video.id}/thumbnail?filename=${encodeURIComponent(t.filename)}`;
    return `<label class="thumb-choice"><input type="radio" name="publish-thumbnail" value="${escapeHtml(t.filename)}" ${checked}><img src="${src}" alt="${escapeHtml(t.filename)}"><span><b>${escapeHtml(t.filename)}</b><small>${badge} · ${formatBytes(t.size_bytes)}</small></span></label>`;
  }).join('');
  container.querySelectorAll('[name="publish-thumbnail"]').forEach(radio => radio.addEventListener('change', () => {
    selectedThumbnailFilename = radio.value;
    const previewImg = $('selected-video-preview').querySelector('.preview-thumb');
    if (previewImg) previewImg.src = `/api/videos/${video.id}/thumbnail?filename=${encodeURIComponent(selectedThumbnailFilename)}`;
  }));
}

function updateSelectedVideo() {
  const video = state.videos.find(v => v.id === $('publish-video').value);
  const preview = $('selected-video-preview');
  const videoId = video?.id || '';
  if (videoId !== lastSelectedVideoId) {
    for (const field of Object.keys(autoFilledMetadata)) {
      const input = $(`publish-${field}`);
      if (input.value === autoFilledMetadata[field]) {
        input.value = video?.[field] || '';
        autoFilledMetadata[field] = input.value;
      }
    }
    selectedThumbnailFilename = video?.thumbnail_files?.[0]?.filename || '';
    lastSelectedVideoId = videoId;
  }
  renderTitleOptions(video);
  renderThumbnailPicker(video);
  if (!video) { preview.classList.add('hidden'); return; }
  preview.classList.remove('hidden');
  const thumbUrl = selectedThumbnailFilename
    ? `/api/videos/${video.id}/thumbnail?filename=${encodeURIComponent(selectedThumbnailFilename)}`
    : `/api/videos/${video.id}/thumbnail`;
  const thumbHtml = video.has_thumbnail
    ? `<img class="preview-thumb" src="${thumbUrl}" alt="">`
    : '';
  const metaParts = [
    escapeHtml(video.filename),
    formatBytes(video.size_bytes),
    formatDuration(video.duration),
    video.width && video.height ? `${video.width}×${video.height}` : 'chưa phân tích metadata',
  ];
  const extraParts = [];
  if (video.video_files && video.video_files.length > 1) extraParts.push(`${video.video_files.length} file video (sẽ hỏi chọn khi đăng)`);
  if (video.has_publish_md) extraParts.push('Đã đọc từ publish.md');
  if (video.tags) extraParts.push(`Tags: ${escapeHtml(video.tags)}`);
  preview.innerHTML = `${thumbHtml}<div class="preview-meta"><div>${metaParts.join(' · ')}</div>${extraParts.length ? `<small>${extraParts.join(' · ')}</small>` : ''}</div>`;
}
function renderTargets() {
  const selectedIds = new Set([...document.querySelectorAll('[name="account-target"]:checked')].map(el => el.value));
  if (!state.accounts.length) { $('target-accounts').innerHTML = `<div class="empty-inline">Chưa có tài khoản. Hãy kết nối tài khoản trước.</div>`; $('target-summary').textContent = 'Chưa chọn kênh'; return; }
  $('target-accounts').innerHTML = groupAccounts(state.accounts).map(group => {
    const meta = platformMeta[group.kind];
    const rows = group.accounts.map(a => {
      const detail = a.platform === 'tiktok'
        ? ' · Draft upload'
        : (a.platform === 'youtube' ? ` · ${privacyLabel(a.settings)}` : '');
      return `<label class="target-account"><input type="checkbox" name="account-target" value="${a.id}" ${selectedIds.has(a.id) ? 'checked' : ''}><span class="platform-logo ${meta.css}">${meta.icon}</span><span class="target-details"><b>${escapeHtml(a.name)}</b><small>${meta.label}${detail}</small></span></label>`;
    }).join('');
    return `<div class="target-group"><label class="target-group-head"><input type="checkbox" data-target-group="${escapeHtml(group.key)}"><span><b>${escapeHtml(group.label)}</b><small>${group.accounts.length} kênh · ${meta.label}</small></span></label><div class="target-group-list">${rows}</div></div>`;
  }).join('');
  document.querySelectorAll('[name="account-target"]').forEach(el => el.addEventListener('change', updateTargetSummary));
  document.querySelectorAll('[data-target-group]').forEach(box => box.addEventListener('change', () => {
    const wrap = box.closest('.target-group');
    wrap.querySelectorAll('[name="account-target"]').forEach(child => { child.checked = box.checked; });
    updateTargetSummary();
  }));
  updateTargetSummary();
}
function updateTargetSummary() {
  const boxes = [...document.querySelectorAll('[name="account-target"]')];
  const n = boxes.filter(box => box.checked).length;
  $('target-summary').textContent = n ? `Đã chọn ${n} kênh · ${n} tác vụ đăng độc lập` : 'Chưa chọn kênh';
  document.querySelectorAll('[data-target-group]').forEach(groupBox => {
    const children = [...groupBox.closest('.target-group').querySelectorAll('[name="account-target"]')];
    const checked = children.filter(box => box.checked).length;
    groupBox.checked = children.length > 0 && checked === children.length;
    groupBox.indeterminate = checked > 0 && checked < children.length;
  });
}
$('select-all-targets').addEventListener('click', () => {
  document.querySelectorAll('[name="account-target"]').forEach(box => { box.checked = true; });
  updateTargetSummary();
});
$('clear-all-targets').addEventListener('click', () => {
  document.querySelectorAll('[name="account-target"]').forEach(box => { box.checked = false; });
  updateTargetSummary();
});
document.querySelectorAll('[name="schedule-mode"]').forEach(el => el.addEventListener('change', () => {
  const mode = document.querySelector('[name="schedule-mode"]:checked').value;
  const needsTime = mode === 'later' || mode === 'youtube';
  $('schedule-field').classList.toggle('hidden', !needsTime);
  $('schedule-field-label').textContent = mode === 'youtube'
    ? 'Ngày và giờ công khai trên YouTube (giờ địa phương)'
    : 'Ngày và giờ đăng (giờ địa phương)';
  if (needsTime && !$('schedule-at').value) {
    const d = new Date(Date.now() + 60*60000); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); $('schedule-at').value = d.toISOString().slice(0,16);
  }
}));

$('submit-publish').addEventListener('click', () => {
  const video_id = $('publish-video').value;
  const account_ids = [...document.querySelectorAll('[name="account-target"]:checked')].map(el => el.value);
  if (!video_id) return toast('Hãy chọn video.', 'error');
  if (!account_ids.length) return toast('Hãy chọn ít nhất một tài khoản đích.', 'error');
  const mode = document.querySelector('[name="schedule-mode"]:checked').value;
  const timeValue = (mode === 'later' || mode === 'youtube') ? $('schedule-at').value : null;
  if ((mode === 'later' || mode === 'youtube') && !timeValue) return toast('Hãy chọn ngày giờ đăng.', 'error');
  if ((mode === 'later' || mode === 'youtube') && new Date(timeValue).getTime() <= Date.now()) return toast('Thời gian lên lịch phải ở tương lai.', 'error');
  if (mode === 'youtube') {
    const nonYt = account_ids.some(id => state.accounts.find(a => a.id === id)?.platform !== 'youtube');
    if (nonYt) return toast('Lên lịch trực tiếp trên YouTube chỉ áp dụng cho tài khoản YouTube.', 'error');
  }
  const scheduled_at = mode === 'later' ? timeValue : null;
  const publish_at = mode === 'youtube' ? timeValue : null;
  const video = state.videos.find(v => v.id === video_id);
  const files = video?.video_files || [];
  const multi = files.length > 1;
  state.pendingPublish = {
    video_id,
    account_ids,
    title: $('publish-title').value,
    description: $('publish-description').value,
    tags: $('publish-tags').value,
    scheduled_at,
    publish_at,
    video_filename: multi ? '' : (video?.filename || ''),
    thumbnail_filename: selectedThumbnailFilename || '',
  };
  const whenText = publish_at
    ? `ngay bây giờ và hẹn công khai trên YouTube vào ${dateTime(publish_at)}`
    : (scheduled_at ? `vào ${dateTime(scheduled_at)}` : 'ngay bây giờ');
  const picker = $('confirm-video-picker');
  if (multi) {
    $('confirm-text').textContent = `Thư mục này có ${files.length} video. Hãy chọn video bạn muốn gửi tới ${account_ids.length} tài khoản ${whenText}:`;
    picker.innerHTML = files.map(f => `
      <label class="video-choice">
        <input type="radio" name="confirm-video-file" value="${escapeHtml(f.filename)}">
        <span><b>${escapeHtml(f.filename)}</b><small>${formatBytes(f.size_bytes)}</small></span>
      </label>`).join('');
    picker.classList.remove('hidden');
    picker.querySelectorAll('[name="confirm-video-file"]').forEach(radio => radio.addEventListener('change', () => {
      if (state.pendingPublish) state.pendingPublish.video_filename = radio.value;
    }));
  } else {
    picker.innerHTML = '';
    picker.classList.add('hidden');
    $('confirm-text').textContent = `${video?.filename || ''} sẽ được gửi tới ${account_ids.length} tài khoản ${whenText}.`;
  }
  $('confirm-modal').classList.remove('hidden');
});
$('confirm-cancel').addEventListener('click', () => $('confirm-modal').classList.add('hidden'));
$('confirm-okay').addEventListener('click', async () => {
  if (!state.pendingPublish) return;
  const video = state.videos.find(v => v.id === state.pendingPublish.video_id);
  if ((video?.video_files || []).length > 1 && !state.pendingPublish.video_filename) {
    return toast('Hãy chọn 1 file video cần đăng trong danh sách.', 'error');
  }
  const btn = $('confirm-okay'); btn.disabled = true; btn.textContent = 'Đang tạo...';
  try {
    await api('/api/jobs', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(state.pendingPublish)});
    $('confirm-modal').classList.add('hidden'); $('publish-form').reset(); autoFilledMetadata.title = ''; autoFilledMetadata.description = ''; autoFilledMetadata.tags = ''; selectedThumbnailFilename = ''; updateSelectedVideo();
    document.querySelector('[name="schedule-mode"][value="now"]').checked = true; $('schedule-field').classList.add('hidden');
    state.pendingPublish = null; toast('Đã tạo lịch đăng. Worker sẽ xử lý theo thời gian đã chọn.'); await loadAll(); showSection('history');
  } catch (err) { toast(err.message, 'error'); }
  finally { btn.disabled = false; btn.textContent = 'Xác nhận'; }
});

function renderJobs() {
  if (!state.jobs.length) { $('jobs-list').innerHTML = `<div class="empty-state"><div class="empty-icon">◷</div><strong>Chưa có lịch đăng</strong><span>Các lần đăng sẽ xuất hiện ở đây.</span></div>`; return; }
  $('jobs-list').innerHTML = state.jobs.map(job => {
    const targets = job.targets.map(t => {
      const meta = platformMeta[t.platform];
      const resultLink = t.result_url && t.result_url.startsWith('https://') ? `<a class="target-open" href="${escapeHtml(t.result_url)}" target="_blank" rel="noopener noreferrer">Mở ↗</a>` : '';
      return `<span class="target-chip">${meta.label}<span class="target-status ${t.status}">${statusLabels[t.status] || t.status}</span>${resultLink}</span>`;
    }).join('');
    const errors = job.targets.filter(t => t.error && ['failed', 'processing'].includes(t.status)).map(t => `<div class="job-error">${escapeHtml(t.account_name)}: ${escapeHtml(t.error)}</div>`).join('');
    const hasFailed = job.targets.some(t => t.status === 'failed');
    const canRetry = hasFailed && !['running', 'processing'].includes(job.status);
    const canCancel = job.status === 'pending';
    const timeMeta = job.publish_at
      ? `${escapeHtml(job.filename)} · Hẹn công khai YT: ${dateTime(job.publish_at)}`
      : `${escapeHtml(job.filename)} · ${dateTime(job.scheduled_at)}`;
    return `<article class="job-card"><div class="job-top"><div><div class="job-title">${escapeHtml(job.title || job.filename)}</div><div class="job-meta">${timeMeta}</div></div>${statusBadge(job.status)}</div><div class="job-targets">${targets}</div>${errors}${job.targets.some(t=>t.status==='draft_uploaded') ? '<div class="job-error" style="color:#8a6ab9">TikTok: Mở TikTok Inbox để xem bản nháp và hoàn tất đăng.</div>' : ''}<div class="job-actions">${canRetry ? `<button class="mini-button" data-retry-job="${job.id}">↻ Thử lại tác vụ lỗi</button>` : ''}${canCancel ? `<button class="mini-button danger" data-cancel-job="${job.id}">Hủy lịch</button>` : ''}</div></article>`;
  }).join('');
  document.querySelectorAll('[data-retry-job]').forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true; try { await api(`/api/jobs/${btn.dataset.retryJob}/retry`, {method:'POST'}); toast('Đã đưa tác vụ lỗi trở lại hàng đợi.'); await loadAll(); }
    catch(err){toast(err.message,'error')} finally{btn.disabled=false}
  }));
  document.querySelectorAll('[data-cancel-job]').forEach(btn => btn.addEventListener('click', async () => {
    try { await api(`/api/jobs/${btn.dataset.cancelJob}/cancel`, {method:'POST'}); toast('Đã hủy lịch.'); await loadAll(); }
    catch(err){toast(err.message,'error')}
  }));
}
function renderRecentJobs() {
  const recent = state.jobs.slice(0,4);
  if (!recent.length) { $('recent-jobs').innerHTML = `<div class="empty-state"><div class="empty-icon">◷</div><strong>Chưa có hoạt động</strong><span>Tạo lịch đăng đầu tiên để bắt đầu.</span></div>`; return; }
  $('recent-jobs').innerHTML = recent.map(j => `<article class="job-card"><div class="job-top"><div><div class="job-title">${escapeHtml(j.title || j.filename)}</div><div class="job-meta">${dateTime(j.scheduled_at)}</div></div>${statusBadge(j.status)}</div><div class="job-targets">${j.targets.map(t=>`<span class="target-chip">${platformMeta[t.platform].label} <span class="target-status ${t.status}">${statusLabels[t.status] || t.status}</span></span>`).join('')}</div></article>`).join('');
}
$('refresh-history').addEventListener('click', loadAll);

const hashSection = location.hash.replace('#','');
if (['overview','videos','publish','accounts','history'].includes(hashSection)) showSection(hashSection);
else showSection('overview');
refreshAccountForm();

const oauthQuery = new URLSearchParams(location.search);
const oauthStatus = oauthQuery.get('youtube_oauth');
if (oauthStatus) {
  oauthQuery.delete('youtube_oauth');
  const query = oauthQuery.toString();
  history.replaceState(null, '', `${location.pathname}${query ? `?${query}` : ''}#accounts`);
  showSection('accounts');
  $('youtube-channel-preview').classList.add('hidden');
}
if (oauthStatus === 'connected') {
  toast('Đã xác minh và kết nối kênh YouTube.');
} else if (oauthStatus === 'multiple_channels') {
  api('/api/accounts/youtube/oauth/channels', { method: 'POST' }).then(({ channels, identity }) => {
    if (!channels.length) {
      toast('Danh sách kênh đã hết hạn. Hãy đăng nhập Google lại.', 'error');
      return;
    }
    state.previewOwnerEmail = identity?.email || '';
    $('youtube-preview-owner').textContent = state.previewOwnerEmail
      ? `Tài khoản Google: ${state.previewOwnerEmail}`
      : '';
    $('youtube-channel-list').innerHTML = channels.map(channel =>
      `<li>${escapeHtml(channel.name)} · ${escapeHtml(channel.id)}</li>`
    ).join('');
    $('youtube-channel-preview').classList.remove('hidden');
  }).catch(error => toast(error.message, 'error'));
} else if (oauthStatus) {
  const errors = {
    expired: 'Phiên kết nối đã hết hạn hoặc không khớp. Hãy bắt đầu lại trong cùng trình duyệt.',
    denied: 'Bạn chưa cấp quyền YouTube trên Google. Hãy thử lại khi sẵn sàng.',
    missing_scope: 'Hãy cấp quyền đọc thông tin kênh và tải video lên YouTube khi đăng nhập lại.',
    channels_failed: 'Không đọc được kênh YouTube. Hãy kiểm tra YouTube Data API v3 đã được bật trong dự án Google Cloud.',
    no_channels: 'Google chưa trả về kênh YouTube nào. Hãy đăng nhập bằng tài khoản quản lý kênh.',
    missing_token: 'Google chưa cấp refresh token. Hãy bắt đầu kết nối lại.',
    exchange_failed: 'Không lấy được token từ Google. Hãy kiểm tra thông tin OAuth trong .env và địa chỉ chuyển hướng.',
    save_failed: 'Đã cấp quyền trên Google nhưng không lưu được tài khoản. Hãy kiểm tra kho dữ liệu và kết nối lại.',
  };
  toast(Object.hasOwn(errors, oauthStatus) ? errors[oauthStatus] : 'Không kết nối được YouTube.', 'error');
}

const fbOauthStatus = oauthQuery.get('facebook_oauth');
if (fbOauthStatus) {
  oauthQuery.delete('facebook_oauth');
  const query = oauthQuery.toString();
  history.replaceState(null, '', `${location.pathname}${query ? `?${query}` : ''}#accounts`);
  showSection('accounts');
  $('facebook-page-picker').classList.add('hidden');
}
if (fbOauthStatus === 'connected') {
  toast('Đã xác minh và kết nối Facebook Page.');
} else if (fbOauthStatus === 'select_pages') {
  api('/api/accounts/facebook/oauth/pages', { method: 'POST' }).then(({ user_name, pages }) => {
    if (!pages.length) {
      toast('Danh sách Facebook Page đã hết hạn. Hãy đăng nhập Facebook lại.', 'error');
      return;
    }
    $('facebook-picker-owner').textContent = user_name
      ? `Tài khoản Facebook: ${user_name} · Tìm thấy ${pages.length} Page`
      : `Tìm thấy ${pages.length} Facebook Page`;
    $('facebook-page-list').innerHTML = pages.map(page => `
      <label class="fb-page-item">
        <input type="checkbox" name="fb-page-choice" value="${escapeHtml(page.id)}" ${page.can_publish ? 'checked' : ''}>
        <span><b>${escapeHtml(page.name)}</b><small>Page ID: ${escapeHtml(page.id)}${page.can_publish ? '' : ' · ⚠ Có thể thiếu quyền đăng bài (CREATE_CONTENT)'}</small></span>
      </label>`).join('');
    $('facebook-page-picker').classList.remove('hidden');
  }).catch(error => toast(error.message, 'error'));
} else if (fbOauthStatus) {
  const fbErrors = {
    expired: 'Phiên đăng nhập Facebook đã hết hạn hoặc không khớp. Hãy thử lại.',
    denied: 'Bạn chưa cấp quyền Facebook Page. Hãy thử lại khi sẵn sàng.',
    no_pages: 'Không tìm thấy Facebook Page nào trong tài khoản này. Hãy chọn ít nhất 1 Page khi cấp quyền trên Facebook.',
    pages_failed: 'Không đọc được danh sách Facebook Page từ Meta Graph API.',
    exchange_failed: 'Không lấy được token từ Meta. Hãy kiểm tra App ID, App Secret và Valid OAuth Redirect URI.',
    save_failed: 'Đã lấy được Facebook Page nhưng không lưu được vào kho dữ liệu.',
  };
  toast(Object.hasOwn(fbErrors, fbOauthStatus) ? fbErrors[fbOauthStatus] : 'Không kết nối được Facebook.', 'error');
}
loadAll();
let fastPollTick = 0;
setInterval(() => {
  if (document.visibilityState !== 'visible') return;
  fastPollTick += 1;
  const hasActiveUpload = state.jobs.some(j => j.status === 'running' || j.status === 'processing');
  if (hasActiveUpload || fastPollTick % 3 === 0) {
    loadAll();
  }
}, 4000);
