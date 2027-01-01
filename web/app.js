(() => {
  "use strict";

  const config = window.FILMSIN_CONFIG || {};
  const API_BASE = String(config.apiBase || "").replace(/\/$/, "");
  const BOT_USERNAME = String(config.botUsername || "");
  const PAGE_SIZE = 30;

  const state = {
    movies: [],
    genres: [],
    genre: "",
    search: "",
    savedOnly: false,
    saved: readSaved(),
    offset: 0,
    total: 0,
    hasMore: false,
    selected: null,
    loading: false,
    sessionToken: sessionStorage.getItem("filmsin:session") || "",
    history: []
  };

  const $ = (selector) => document.querySelector(selector);
  const grid = $("#movieGrid");
  const toast = $("#toast");

  let latestPosterUrl = "";

  function applyHeaderBackdrop() {
    const header = $("#topbar");
    if (!header) return;
    const light = document.body.dataset.theme === "light";
    header.style.backgroundImage = latestPosterUrl
      ? (light
        ? 'linear-gradient(90deg,rgba(248,249,251,.86),rgba(248,249,251,.64)),url("' + latestPosterUrl.replace(/["\\]/g, "") + '")'
        : 'linear-gradient(90deg,rgba(10,12,16,.82),rgba(10,12,16,.58)),url("' + latestPosterUrl.replace(/["\\]/g, "") + '")')
      : "";
    header.classList.toggle("has-movie-backdrop", Boolean(latestPosterUrl));
  }

  function applyTheme(theme) {
    const selected = theme === "light" ? "light" : "dark";
    document.body.dataset.theme = selected;
    applyHeaderBackdrop();
    const button = $("#themeToggle");
    const icon = $("#themeIcon");
    if (button && icon) {
      icon.textContent = selected === "dark" ? "☼" : "☾";
      button.setAttribute("aria-label", selected === "dark" ? "Light rejimga o'tish" : "Dark rejimga o'tish");
      button.title = selected === "dark" ? "Light mode" : "Dark mode";
    }
    try { localStorage.setItem("filmsin:theme", selected); } catch {}
  }

  function initTheme() {
    let saved = "dark";
    try { saved = localStorage.getItem("filmsin:theme") || "dark"; } catch {}
    applyTheme(saved);
  }


  function readSaved() {
    try {
      const parsed = JSON.parse(localStorage.getItem("filmsin:saved") || "[]");
      return Array.isArray(parsed) ? parsed.map(String) : [];
    } catch {
      return [];
    }
  }

  function saveSaved() {
    localStorage.setItem("filmsin:saved", JSON.stringify(state.saved));
    if (state.sessionToken) fetch(apiUrl("/api/me/saved"), { method: "PUT", headers: { "Content-Type": "application/json", "Authorization": "Bearer " + state.sessionToken }, body: JSON.stringify({ codes: state.saved }) }).catch(() => {});
  }

  function saveSavedLocalOnly() { localStorage.setItem("filmsin:saved", JSON.stringify(state.saved)); }

  function showProfileDetails(user) {
    $("#telegramLogin").hidden = true;
    $("#profileHint").textContent = "Telegram profilingiz FilmsIn bilan bog‘langan.";
    $("#profileDetails").hidden = false;
    const avatar = user.avatar_url ? '<img src="' + escapeHTML(user.avatar_url) + '" alt="Profil rasmi">' : escapeHTML((user.first_name || user.name || "F").slice(0, 1).toUpperCase());
    $("#profileDetails").innerHTML = '<div class="profile-identity"><div class="profile-avatar">' + avatar + '</div><div><strong>' + escapeHTML(user.name || "FilmsIn foydalanuvchisi") + '</strong><small>@' + escapeHTML(user.username || "telegram") + '</small></div></div><dl><div><dt>Telefon</dt><dd>' + escapeHTML(user.phone || "—") + '</dd></div><div><dt>Til</dt><dd>' + escapeHTML(({uz:"O‘zbekcha",ru:"Русский",en:"English"})[user.language] || "O‘zbekcha") + '</dd></div><div><dt>Telegram ID</dt><dd>' + escapeHTML(user.id) + '</dd></div></dl><p class="profile-stats">Saqlangan kinolar: ' + state.saved.length + '</p>';
    $("#profileDetails").insertAdjacentHTML("beforeend", '<label class="profile-language-label" for="profileLanguage">Sayt tili</label><select id="profileLanguage"><option value="uz">O‘zbekcha</option><option value="ru">Русский</option><option value="en">English</option></select>');
    $("#profileLanguage").value = user.language || "uz";
    const historyMarkup = state.history.length ? state.history.slice(0, 5).map(item => '<button class="profile-history-item" data-code="' + escapeHTML(String(item.movie_code).padStart(3, "0")) + '">' + escapeHTML(item.title || ("Kino #" + item.movie_code)) + '</button>').join("") : '<p class="profile-history-empty">Hali ko‘rilgan kinolar yo‘q.</p>';
    $("#profileDetails").insertAdjacentHTML("beforeend", '<div class="profile-history"><strong>Oxirgi tomosha qilinganlar</strong>' + historyMarkup + '</div>');
  }

  async function consumeBotLoginToken() {
    const params = new URLSearchParams(window.location.search);
    const token = params.get("login_token");
    if (!token) return;
    params.delete("login_token");
    const cleanUrl = window.location.pathname + (params.toString() ? "?" + params.toString() : "") + window.location.hash;
    window.history.replaceState({}, document.title, cleanUrl);
    try {
      const response = await fetch(apiUrl("/api/auth/bot-link"), {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ token })
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || data.error || "Saytga kirish havolasi eskirgan. Botdan yangi havola oling.");
      state.sessionToken = data.session_token || "";
      if (!state.sessionToken) throw new Error("Sayt sessiyasi yaratilmadi.");
      sessionStorage.setItem("filmsin:session", state.sessionToken);
      await syncProfileData();
      if (!state.sessionToken) throw new Error("Profil ma'lumotlari yuklanmadi. Sahifani yangilab, botdan /site havolasini qayta oling.");
      $("#profilePanel").classList.add("open");
      $("#profilePanel").setAttribute("aria-hidden", "false");
      showToast("Telegram profilingiz FilmsIn saytiga ulandi.");
    } catch (error) {
      showToast(error.message || "Profilni ulashda xatolik yuz berdi.");
    }
  }

  async function syncProfileData() {
    if (!state.sessionToken) return;
    try {
      const headers = { "Authorization": "Bearer " + state.sessionToken };
      const profile = await fetch(apiUrl("/api/me"), { headers }).then(r => { if (!r.ok) throw new Error("Session expired"); return r.json(); });
      const saved = await fetch(apiUrl("/api/me/saved"), { headers }).then(r => { if (!r.ok) throw new Error("Session expired"); return r.json(); });
      const history = await fetch(apiUrl("/api/me/history"), { headers }).then(r => r.ok ? r.json() : ({ items: [] }));
      state.saved = Array.isArray(saved.items) ? saved.items : [];
      state.history = Array.isArray(history.items) ? history.items : [];
      saveSavedLocalOnly(); renderMovies(); showProfileDetails(profile.user);
    } catch (error) { state.sessionToken = ""; sessionStorage.removeItem("filmsin:session"); }
  }

  function escapeHTML(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[char]);
  }

  function showToast(message) {
    toast.textContent = message;
    toast.classList.add("show");
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => toast.classList.remove("show"), 2600);
  }

  function apiUrl(path) {
    return (API_BASE || window.location.origin) + path;
  }

  async function api(path) {
    const response = await fetch(apiUrl(path), {
      headers: { "Accept": "application/json" }
    });
    if (!response.ok) {
      const message = await response.text().catch(() => "");
      throw new Error(message || "Serverdan javob olishda xatolik");
    }
    return response.json();
  }

  function queryString() {
    const params = new URLSearchParams();
    params.set("limit", String(PAGE_SIZE));
    params.set("offset", String(state.offset));
    if (state.search) params.set("search", state.search);
    if (state.genre) params.set("genre", state.genre);
    return params.toString();
  }

  async function loadMovies({ reset = true } = {}) {
    if (state.loading) return;
    if (reset) {
      state.offset = 0;
      state.movies = [];
    }
    state.loading = true;
    $("#loadMore").hidden = true;
    if (!state.movies.length) {
      grid.innerHTML = '<div class="loading-state"><span class="loader"></span><p>Kinolar yuklanmoqda...</p></div>';
    }

    try {
      const result = await api("/api/movies?" + queryString());
      const incoming = Array.isArray(result.items) ? result.items : [];
      state.movies = reset ? incoming : [...state.movies, ...incoming];
      state.total = Number(result.pagination?.total || 0);
      state.hasMore = Boolean(result.pagination?.has_more);
      renderMovies();
      $("#catalogCount").textContent = state.total + " ta film";
      $("#loadMore").hidden = !state.hasMore || state.savedOnly;
      const latestResult = await api("/api/movies/latest").catch(() => ({ movie: null }));
      updateHero(latestResult.movie);
    } catch (error) {
      console.error("FilmsIn catalog API:", error);
      if (!state.movies.length) {
        grid.innerHTML = '<div class="empty-state"><strong>Katalogga ulanib bo‘lmadi</strong><span>API manzilini web/config.js faylida tekshiring va bot serverini ishga tushiring.</span></div>';
      }
      $("#catalogCount").textContent = "Server bilan aloqa yo‘q";
    } finally {
      state.loading = false;
    }
  }

  async function loadGenres() {
    try {
      const result = await api("/api/genres");
      state.genres = Array.isArray(result.items) ? result.items : [];
      renderGenres();
    } catch (error) {
      console.warn("FilmsIn genres:", error);
    }
  }

  function renderGenres() {
    const container = $("#genreChips");
    const items = [{ name: "Barchasi", value: "" }, ...state.genres.map(item => ({
      name: item.name, value: item.name
    }))];
    container.innerHTML = items.map(item => {
      const active = state.genre === item.value;
      return '<button class="chip' + (active ? ' active' : '') +
        '" data-genre="' + escapeHTML(item.value) + '">' +
        escapeHTML(item.name) + '</button>';
    }).join("");
  }

  function renderMovies() {
    let list = state.movies;
    if (state.savedOnly) {
      list = list.filter(movie => state.saved.includes(String(movie.code)));
    }

    if (!list.length) {
      grid.innerHTML = state.savedOnly
        ? '<div class="empty-state"><strong>Saqlangan kinolar yo‘q</strong><span>Yoqtirgan filmingizdagi ♡ tugmasini bosing.</span></div>'
        : '<div class="empty-state"><strong>Film topilmadi</strong><span>Boshqa nom yoki janr orqali qidirib ko‘ring.</span></div>';
      return;
    }

    grid.innerHTML = list.map((movie, index) => {
      const code = String(movie.code);
      const saved = state.saved.includes(code);
      const image = movie.poster_url
        ? '<img src="' + escapeHTML(movie.poster_url) + '" alt="' + escapeHTML(movie.title) + '" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
        : "";
      return '<article class="movie-card" data-code="' + escapeHTML(code) + '" style="animation-delay:' + Math.min(index * 35, 280) + 'ms">' +
        '<div class="poster-wrap">' + image +
        '<span class="poster-code">#' + escapeHTML(code.padStart(3, "0")) + '</span>' +
        '<button class="poster-save' + (saved ? ' saved' : '') + '" data-save="' + escapeHTML(code) + '" aria-label="Saqlash">' + (saved ? "♥" : "♡") + '</button>' +
        '</div><div class="movie-info"><div class="movie-title">' + escapeHTML(movie.title) +
        '</div><div class="movie-sub"><span>' + escapeHTML(movie.year || movie.genre || "FilmsIn") +
        (movie.genre ? " · " + escapeHTML(movie.genre) : "") + '</span><span>' + Number(movie.views || 0) + ' ko‘rish</span></div></div></article>';
    }).join("");
    grid.querySelectorAll(".poster-wrap img").forEach(image => {
      image.addEventListener("error", () => {
        if (image.dataset.fallbackTried) {
          image.style.display = "none";
          image.parentElement.classList.add("poster-error");
          return;
        }
        image.dataset.fallbackTried = "1";
        const card = image.closest(".movie-card");
        image.src = apiUrl("/api/movies/" + encodeURIComponent(card.dataset.code) + "/poster?refresh=1");
      });
    });
  }

  function updateHero(latestMovie) {
    const featured = latestMovie || state.movies.find(movie => movie.is_featured) || state.movies[0];
    if (!featured) return;
    $("#heroTitle").innerHTML = escapeHTML(featured.title) + '<br><em>FilmsIn tanlovi.</em>';
    $("#heroDescription").textContent = featured.description || "Ushbu filmni FilmsIn katalogidan toping va Telegram bot orqali tomosha qilishni boshlang.";
    $("#heroMeta").innerHTML = '<span>★ FILMSIN TAVSIYASI</span><span>•</span><span>' +
      escapeHTML(featured.year || "KINO") + '</span><span>•</span><span>' +
      escapeHTML(featured.genre || "KATALOG") + '</span>';
    $("#heroBackdrop").style.backgroundImage = featured.poster_url
      ? 'url("' + featured.poster_url.replace(/["\\]/g, "") + '")'
      : "linear-gradient(110deg,#11151d,#252a33 50%,#090a0d)";
    latestPosterUrl = featured.poster_url || "";
    applyHeaderBackdrop();
    $("#heroInfo").onclick = () => openMovie(featured.code);
  }

  async function openMovie(code) {
    try {
      const result = await api("/api/movies/" + encodeURIComponent(String(code).padStart(3, "0")));
      showMovie(result.movie);
    } catch {
      const movie = state.movies.find(item => String(item.code) === String(code));
      if (movie) showMovie(movie);
      else showToast("Film ma’lumotini yuklab bo‘lmadi.");
    }
  }

  function showMovie(movie) {
    if (!movie) return;
    state.selected = movie;
    $("#detailCover").style.backgroundImage = movie.poster_url ? 'url("' + movie.poster_url.replace(/["\\]/g, "") + '")' : "linear-gradient(135deg,#272b33,#111318)";
    $("#detailTitle").textContent = movie.title;
    $("#detailCode").textContent = "#" + String(movie.code).padStart(3, "0");
    $("#detailMeta").innerHTML = [
      movie.year || "",
      movie.genre || "",
      movie.duration || "",
      movie.views ? movie.views + " ko‘rish" : ""
    ].filter(Boolean).map((item, i) =>
      '<span' + (i === 0 ? ' class="gold"' : '') + '>' + escapeHTML(item) + '</span>'
    ).join("");
    $("#detailDescription").textContent = movie.description || "Ushbu film haqida tavsif hozircha kiritilmagan.";
    const botUrl = movie.telegram_url || (BOT_USERNAME
      ? "https://t.me/" + BOT_USERNAME + "?start=" + movie.code
      : "");
    const watch = $("#watchTelegram");
    watch.href = botUrl || "https://t.me/";
    watch.onclick = (event) => {
      if (!botUrl || botUrl === "https://t.me/") {
        event.preventDefault();
        showToast("Bot havolasi API sozlamalarida topilmadi.");
      }
    };
    updateSaveButton();
    $("#movieModal").classList.add("open");
    $("#movieModal").setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
  }

  function closeModal() {
    $("#movieModal").classList.remove("open");
    $("#movieModal").setAttribute("aria-hidden", "true");
    document.body.style.overflow = "";
  }

  function updateSaveButton() {
    if (!state.selected) return;
    const saved = state.saved.includes(String(state.selected.code));
    $("#saveMovie").textContent = saved ? "♥ Saqlangan" : "♡ Saqlash";
  }

  function toggleSaved(code) {
    const value = String(code);
    if (state.saved.includes(value)) {
      state.saved = state.saved.filter(item => item !== value);
      showToast("Saqlanganlardan olib tashlandi.");
    } else {
      state.saved.push(value);
      showToast("Film saqlanganlarga qo‘shildi.");
    }
    saveSaved();
    updateSaveButton();
    renderMovies();
  }

  function openSearchPanel() {
    const panel = $("#searchSection");
    panel.classList.add("open");
    $("#focusSearch").setAttribute("aria-expanded", "true");
    window.setTimeout(() => $("#searchInput").focus(), 120);
  }

  function closeSearchPanel() {
    $("#searchSection").classList.remove("open");
    $("#focusSearch").setAttribute("aria-expanded", "false");
  }

  function setPage(page) {
    state.savedOnly = page === "saved";
    document.querySelectorAll("[data-page]").forEach(link => {
      link.classList.toggle("active", link.dataset.page === page);
    });
    const names = { home: "Bosh sahifa", search: "Qidiruv", genres: "Janrlar", saved: "Saqlanganlar" };
    if ($("#currentSection")) $("#currentSection").textContent = names[page] || "Bosh sahifa";
    if (page === "search") {
      openSearchPanel();
    } else if (page === "genres") {
      $("#genresSection").scrollIntoView({ behavior: "smooth" });
    } else if (page === "saved") {
      $("#genresSection").scrollIntoView({ behavior: "smooth" });
      renderMovies();
    } else {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  function performSearch() {
    state.search = $("#searchInput").value.trim();
    const code = $("#codeInput").value.trim();
    if (code) {
      if (!/^\d{3}$/.test(code)) {
        showToast("Kino kodi 3 xonali bo‘lishi kerak.");
        return;
      }
      openMovie(code);
      return;
    }
    state.savedOnly = false;
    closeSearchPanel();
    loadMovies({ reset: true });
  }

  document.addEventListener("click", event => {
    const genre = event.target.closest("[data-genre]");
    if (genre) {
      state.genre = genre.dataset.genre;
      state.savedOnly = false;
      renderGenres();
      loadMovies({ reset: true });
      return;
    }
    const save = event.target.closest("[data-save]");
    if (save) {
      event.stopPropagation();
      toggleSaved(save.dataset.save);
      return;
    }
    const card = event.target.closest("[data-code]");
    if (card) {
      openMovie(card.dataset.code);
      return;
    }
    const page = event.target.closest("[data-page]");
    if (page) {
      event.preventDefault();
      setPage(page.dataset.page);
      return;
    }
    if (event.target.closest("[data-close-modal]")) closeModal();
  });

  $("#searchButton").addEventListener("click", performSearch);
  $("#searchInput").addEventListener("keydown", event => {
    if (event.key === "Enter") performSearch();
  });
  $("#codeInput").addEventListener("keydown", event => {
    if (event.key === "Enter") performSearch();
  });
  $("#codeInput").addEventListener("input", event => {
    event.target.value = event.target.value.replace(/\D/g, "").slice(0, 3);
  });
  $("#focusSearch").addEventListener("click", () => {
    if ($("#searchSection").classList.contains("open")) closeSearchPanel();
    else openSearchPanel();
  });
  $("#themeToggle").addEventListener("click", () => {
    applyTheme(document.body.dataset.theme === "dark" ? "light" : "dark");
  });
  let phoneVerificationTimer = null;

  function openProfile() {
    const panel = $("#profilePanel");
    panel.classList.add("open");
    panel.setAttribute("aria-hidden", "false");
    const host = $("#telegramLogin");
    host.innerHTML = "";
    host.hidden = false;
    $("#profileDetails").hidden = true;
    if (state.sessionToken) { syncProfileData(); return; }
    $("#profileHint").textContent = "Telefon raqamingizni kiriting. Botga o'tib, aynan shu raqamli Telegram akkauntingizdan kontakt yuboring. Shundan keyin profilingiz yaratiladi.";
    host.innerHTML = '<form class="phone-login-form" id="phoneLoginForm"><label for="phoneLoginInput">Telefon raqami</label><input id="phoneLoginInput" type="tel" inputmode="tel" autocomplete="tel" placeholder="+998 90 123 45 67" required><button class="btn btn-gold" type="submit">Telegram orqali tasdiqlash ↗</button><p>Masalan: +998 90 123 45 67. Telegram kontakt yuborilgandan keyin profilingiz saqlanadi.</p></form>';
    $("#phoneLoginForm").addEventListener("submit", startPhoneVerification);
  }

  async function startPhoneVerification(event) {
    event.preventDefault();
    const host = $("#telegramLogin");
    const phone = $("#phoneLoginInput").value.trim();
    const button = event.submitter;
    if (button) { button.disabled = true; button.textContent = "Tekshirilmoqda..."; }
    try {
      const response = await fetch(apiUrl("/api/auth/phone-start"), {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ phone })
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.message || data.error || "Tasdiqlashni boshlashda xatolik.");
      host.innerHTML = '<div class="phone-verification-pending"><strong>Telegram orqali ro‘yxatdan o‘ting</strong><p>Botni oching va telefon raqamingizni Telegram tugmasi orqali yuboring. Profil faqat kontakt yuborilgandan keyin yaratiladi.</p><a class="btn btn-gold" href="' + escapeHTML(data.bot_url) + '" target="_blank" rel="noopener">Telegram botni ochish ↗</a><small>Havola 5 daqiqa amal qiladi. Tasdiqlangach profilingiz avtomatik ochiladi.</small></div>';
      pollPhoneVerification(data.token);
    } catch (error) {
      showToast(error.message || "Tasdiqlashda xatolik yuz berdi.");
      if (button) { button.disabled = false; button.textContent = "Telegram orqali tasdiqlash ↗"; }
    }
  }

  function pollPhoneVerification(token) {
    if (phoneVerificationTimer) clearTimeout(phoneVerificationTimer);
    const check = async () => {
      try {
        const response = await fetch(apiUrl("/api/auth/phone-status?token=" + encodeURIComponent(token)), {
          headers: { "Accept": "application/json" }
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.message || data.error || "Tasdiqlash muddati tugadi. Qaytadan urinib ko‘ring.");
        if (data.status === "verified") {
          state.sessionToken = data.session_token || "";
          if (!state.sessionToken) throw new Error("Sayt sessiyasi yaratilmadi.");
          sessionStorage.setItem("filmsin:session", state.sessionToken);
          await syncProfileData();
          if (state.sessionToken) showToast("Telegram profilingiz tasdiqlandi va saytga ulandi.");
          return;
        }
        phoneVerificationTimer = setTimeout(check, 2000);
      } catch (error) {
        showToast(error.message || "Tasdiqlash holatini tekshirib bo‘lmadi.");
      }
    };
    phoneVerificationTimer = setTimeout(check, 1800);
  }

  document.addEventListener("change", async event => {
    if (event.target.id !== "profileLanguage" || !state.sessionToken) return;
    try {
      const response = await fetch(apiUrl("/api/me/language"), {
        method: "PATCH",
        headers: { "Content-Type": "application/json", "Authorization": "Bearer " + state.sessionToken },
        body: JSON.stringify({ language: event.target.value })
      });
      if (!response.ok) throw new Error("Tilni saqlab bo‘lmadi");
      showToast("Til sozlamasi saqlandi.");
    } catch (error) { showToast(error.message); }
  });

  function closeProfile() {
    $("#profilePanel").classList.remove("open");
    $("#profilePanel").setAttribute("aria-hidden", "true");
  }
  $("#mobileProfile").addEventListener("click", openProfile);
  $("#profileButton").addEventListener("click", openProfile);
  document.addEventListener("click", event => {
    if (event.target.closest("[data-close-profile]")) closeProfile();
  });
  $("#heroExplore").addEventListener("click", () => $("#genresSection").scrollIntoView({ behavior: "smooth" }));
  $("#clearFilters").addEventListener("click", () => {
    state.genre = "";
    state.search = "";
    state.savedOnly = false;
    $("#searchInput").value = "";
    $("#codeInput").value = "";
    renderGenres();
    loadMovies({ reset: true });
  });
  $("#loadMore").addEventListener("click", () => {
    state.offset += PAGE_SIZE;
    loadMovies({ reset: false });
  });
  $("#saveMovie").addEventListener("click", () => {
    if (state.selected) toggleSaved(state.selected.code);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") { closeModal(); closeSearchPanel(); }
    if (event.key === "/" && !["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)) {
      event.preventDefault();
      setPage("search");
    }
  });

  initTheme();
  if (BOT_USERNAME) $("#telegramLink").href = "https://t.me/" + BOT_USERNAME;
  loadGenres();
  loadMovies();
  if (state.sessionToken) syncProfileData();
  consumeBotLoginToken();
})();
