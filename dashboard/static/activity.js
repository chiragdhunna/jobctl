import { $, all, api, bind, check, esc, field, modal, notify, opt, when } from "./ui.js";

const modes = {discover:"Search only", preview:"Prepare CVs", live:"Auto-apply"};
const ages = [[24,"Last 24 hours"],[72,"Last 3 days"],[168,"Last 7 days"],[336,"Last 14 days"],
  [720,"Last 30 days"],[2160,"Last 90 days"],[0,"Any date"]];
export const ageOptions = value => ages.map(([n,label]) => opt(n,label,n===value)).join("");
export const state = {};
let last, pending;

function cycleDetails(cycle) {
  if (!cycle) return "";
  const results = {...cycle["company boards"], ...cycle["web boards"]};
  const stats = cycle.applications;
  return `<details><summary>Last search</summary><div class="stack">
    <p>${cycle.matching?.scored ?? 0} scored · ${cycle.matching?.queued ?? 0} matches
    ${stats ? ` · ${stats.prepared} prepared · ${stats.submitted} submitted · ${stats.review} for review` : ""}</p>
    ${Object.entries(results).map(([key,v]) => `<div class="row"><strong>${esc(key)}</strong>
      <span>${v.skipped ? esc(v.skipped) : v.error ? "Error · " + esc(v.error) :
        `${Number(v.found||0)} found · ${Number(v.new||0)} new${v.warnings?.length ? " · " + v.warnings.length + " warnings" : ""}`}</span></div>`).join("")}
    </div></details>`;
}

function renderStatus(s, refresh) {
  const active = s.running;
  const running = active && !s.stopping;
  const name = s.stopping ? "Stopping…" : active ? modes[s.mode] :
    s.stage === "finished" ? "Search complete" : "Search stopped";
  const live = active && s.mode === "live";
  const batch = s.last_cycle?.applications;
  const result = batch ? `${batch.prepared} prepared · ${batch.submitted} submitted · ${batch.review} for review` :
    s.last_cycle?.matching ? `${s.last_cycle.matching.scored} jobs scored.` : "";
  const pace = s.next_run && running ? "Next search " + when(s.next_run) :
    active ? s.latest?.message || "Latest step · " + s.stage : s.latest?.message || result || "Start a search to check for new postings.";
  const detail = live ? `Submissions enabled · Up to ${s.options.cap} per search.${s.options.remember?" Resumes on launch until stopped.":""}` :
    active && s.mode === "preview" ? "Preparing files only. Nothing will be sent." : "Auto-apply is off.";
  const html = `<div><strong class="${live?"live":running?"on":""}">${esc(name)}</strong>
    <p>${esc(detail)} ${esc(pace)}</p></div>
    <div class="actions">${active ? `<button id="run-info" class="quiet">Details</button>
      <button id="stop" ${s.stopping?"disabled":""}>Stop</button>` :
      `<button id="run" class="primary">Start search</button>`}</div>`;
  if (last !== html) {
    last = html;
    $("#activity").innerHTML = html;
    if (active) {
      bind("#run-info", () => {
        const opts = state.options;
        modal("Search details", `<p>${esc(modes[state.mode])} · ${opts.continuous ? `Every ${state.interval} minutes` : "Once"}</p>
          ${state.mode!=="discover" ? `<p>Up to ${opts.cap} per run · ${opts.max_age_hours ? opts.max_age_hours + " hours" : "Any age"} · ${opts.include_undated?"Including":"Excluding"} undated jobs</p>` : ""}
          ${state.mode==="live" ? `<p>${esc(opts.platforms.join(", "))}</p>` : ""}
          <p>To change modes, stop the search and choose Start search.</p>${cycleDetails(state.last_cycle)}`);
      });
      bind("#stop", async () => { await api("/worker/stop",{}); await refresh(); });
    } else bind("#run", () => runDialog(refresh));
  }
  const total = (s.counts.queued || 0) + (s.counts.scored || 0);
  $("#job-summary").textContent = `${s.counts.queued || 0} matches waiting · ${total} saved jobs · ${s.recent_matches} posted in the last 7 days`;
  const cycle = s.last_cycle;
  const reasons = cycle?.matching?.exclusions;
  const breakdown = $("#breakdown");
  if (breakdown && reasons && breakdown.dataset.run !== String(cycle.run_id)) {
    breakdown.dataset.run = cycle.run_id;
    const {scored, queued} = cycle.matching;
    const review = cycle.applications?.review || 0;
    const submitted = cycle.applications?.submitted || 0;
    breakdown.hidden = !scored;
    breakdown.open = !queued;
    $("#match-reasons").innerHTML = `<p>Last search found ${queued} matches among ${scored} scored jobs.
      ${submitted} submitted · ${review} need review. See <a href="#applications">Applications</a> for details.</p>
      <div class="actions">${Object.entries(reasons).map(([key,n])=>
        `<span class="chip">${esc(key)} · ${Number(n)}</span>`).join("")}</div>
      <small>A job may miss several requirements. Saved jobs can include older listings. Live applications require a fresh source check.</small>`;
  }
  const nav = $('nav a[href="#applications"]');
  nav.textContent = "Applications" + (s.counts.needs_review ? ` (${s.counts.needs_review})` : "");
}

export async function refreshStatus(onChange) {
  if (pending) return pending;
  pending = (async () => {
    try {
      const next = await api("/worker?brief=true");
      const changed = !$("#offline").hidden || state.counts && (
        state.last_cycle?.run_id !== next.last_cycle?.run_id ||
        JSON.stringify(state.counts) !== JSON.stringify(next.counts) || state.verified !== next.verified);
      for (const key of Object.keys(state)) delete state[key];
      Object.assign(state,next);
      $("#offline").hidden = true;
      $("#activity").hidden = false;
      renderStatus(next, () => refreshStatus(onChange));
      if (changed) onChange();
    } catch {
      $("#offline").hidden = false;
      $("#activity").hidden = true;
    } finally { pending = null; }
  })();
  return pending;
}

function runDialog(refresh) {
  modal("Start search", `<form id="run-form">
    <label>What should jobctl do?<select id="mode">
      <option value="discover">Find and rank jobs only</option>
      <option value="preview">Find jobs and prepare CVs and letters</option>
      <option value="live">Auto-apply to matching jobs</option>
    </select></label>
    <p id="mode-note"></p>
    ${check("repeat",`Keep running every ${state.interval} minutes until stopped`,true)}
    <div id="batch" class="stack" hidden>
      <div class="pair"><label>Posting age<select id="window">${ageOptions(168)}</select></label>
      ${field("cap","Maximum per run",state.cap,'type="number" min="1" max="100" required')}</div>
      ${check("undated","Include jobs without a posting date")}
      <small>Minimum fit ${state.threshold}/100. These settings are separate from your list filters.</small>
      <div class="entry" role="status" id="estimate"></div>
      <div id="live" class="stack" hidden>
        <h3>Enabled portals</h3><div class="grid" id="portals">${state.portals.map(p=>check(p,p,true)).join("")}</div>
        <p class="danger">This mode can submit applications to employers. It only uses jobs seen again during this run. Unknown questions require review.</p>
        ${check("remember","Resume auto-apply when I reopen jobctl.py until I click Stop.")}
        ${check("approve","I authorize real submissions with these settings.")}
      </div>
    </div>
    <p id="block" class="error"></p>
    <button id="begin" class="primary"></button></form>${cycleDetails(state.last_cycle)}`);
  function options() {
    const mode = $("#mode").value;
    const result = {mode, continuous:$("#repeat").checked};
    if (mode !== "discover") Object.assign(result, {max_age_hours:+$("#window").value,
      include_undated:$("#undated").checked,cap:+$("#cap").value});
    if (mode === "live") {
      result.platforms = all("#portals input:checked").map(i=>i.id);
      result.remember = result.continuous && $("#remember").checked;
    }
    return result;
  }
  let version = 0;
  async function estimate() {
    const ticket = ++version;
    const output = $("#estimate");
    const data = options();
    if (data.mode === "discover" || !$("#cap").checkValidity()) {
      output.textContent = "";
      return;
    }
    output.textContent = "Checking saved matches…";
    try {
      const counts = await api("/worker/estimate", data);
      if (ticket !== version) return;
      const detail = data.mode === "live" ? "Availability will be checked again." : "Jobs with saved CVs are excluded.";
      const count = counts.eligible === 1 ? "1 saved job qualifies." : `${counts.eligible} saved jobs qualify.`;
      const limit = counts.eligible > counts.batch ? ` Up to ${counts.batch} per run.` : "";
      output.textContent = `${count}${limit} ${detail} A fresh search may find more.`;
    } catch {
      if (ticket === version) output.textContent = "Saved job count unavailable. Check your filters.";
    }
  }
  function sync() {
    const mode = $("#mode").value;
    const live = mode === "live";
    $("#batch").hidden = mode === "discover";
    $("#live").hidden = !live;
    $("#remember").disabled = !$("#repeat").checked;
    $("#mode-note").textContent = {
      discover:"Search public sources and rank jobs locally. No applications will be sent.",
      preview:"Prepare PDFs for new matches without saved versions. No applications will be sent.",
      live:"Only supported employer boards can receive applications."
    }[mode];
    const blocked = mode !== "discover" && !state.verified ? "Confirm your profile in My CV first." :
      live && state.dry_run ? "Live mode is disabled by AUTOMATION_DRY_RUN. Restart after changing .env." :
      live && !$("#portals input:checked") ? "Select a configured portal." : "";
    $("#block").textContent = blocked;
    $("#block").hidden = !blocked;
    $("#begin").disabled = !!blocked || (live && !$("#approve").checked);
    $("#begin").textContent = live ? "Start auto-apply" : mode==="discover" ? "Start searching" : "Start preparing";
  }
  $("#run-form").oninput = e => {
    if (e.target.id !== "approve") {
      $("#approve").checked = false;
      estimate();
    }
    sync();
  };
  sync();
  bind("#run-form", async () => {
    const data = options();
    if (data.mode === "live") data.confirm = $("#approve").checked;
    await api("/worker/start",data);
    $("dialog").close();
    await refresh();
  },"submit");
}

export async function settings(refresh) {
  const s = await api("/settings");
  const groups = ["platform_toggles","source_toggles"];
  modal("Settings", `<form id="preferences">
    <div class="pair">
      ${field("threshold","Minimum match score",s.score_threshold,'type="number" min="0" max="100" required')}
      ${field("interval","Minutes between searches",s.run_interval_minutes,'type="number" min="1" required')}
    </div>
    <p>Jobctl ranks roles locally using your CV. You can change the target roles and locations in config/keywords.yaml.</p>
    <details><summary>Search sources</summary><div class="stack">
    ${groups.map(group=>`<div class="grid" id="${group}">${Object.entries(s[group]).map(
      ([key,on])=>check(esc(key),key.replaceAll("_"," "),on)).join("")}</div>`).join("")}
    </div></details>
    <button class="primary">Save settings</button>
    </form>
    <details><summary>AI provider · ${esc(s.llm_provider_configured)}</summary>
      <p>${s.llm_provider_configured==="ollama"?"Local inference only. Hosted API keys are inactive.":"Hosted inference enabled. AI requests can send data to this provider."} Search and job scoring run locally.</p>
      ${s.local_letter_ranking?"<p>For jobs with a master PDF, Ollama ranks verified examples for the letter. CV edits use local rules.</p>":""}
      <button id="models">Check provider status</button><p id="model-info"></p>
    </details>${cycleDetails(state.last_cycle)}`);
  bind("#models",async()=>{
    const d = await api("/settings/llm-status");
    const local = d.ollama.reachable ? d.ollama.selected || d.ollama.installed.join(", ") || "No models installed" : "Unavailable";
    $("#model-info").textContent = `Active provider · ${d.active_provider}. Last used · ${d.last_used || "None"}. Ollama · ${local}. ${d.local_only?"Hosted fallback disabled.":`Cooldown · ${d.cooldown_seconds}s.`}`;
  });
  bind("#preferences",async()=>{
    if (state.running && state.mode==="live") throw Error("Stop auto-apply before changing settings.");
    const data = {score_threshold:+$("#threshold").value,run_interval_minutes:+$("#interval").value};
    groups.forEach(group=> data[group] = Object.fromEntries(all("#"+group+" input").map(i=>[i.id,i.checked])));
    await api("/settings",data,"PUT");
    $("dialog").close();
    notify("Settings saved. Updating matches…");
    if (!state.running || state.stage==="waiting") await api("/jobs/score?refresh=true",{});
    await refresh();
    notify("Settings saved. Timing changes take effect after the next search.");
  },"submit");
}
