import { $, all, api, area, bind, buildPacket, chips, esc, external, field, modal, notify, posted, when } from "./ui.js";
import { state, refreshStatus, settings, ageOptions } from "./activity.js";
import { showProfile } from "./profile.js";
import { outreach } from "./outreach.js";

const size = 20;
let offset = 0, query = 0;
const page = () => ["cv","applications"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "jobs";
const poll = () => refreshStatus(() => {
  if (page() !== "cv") refreshList().catch(e => notify(e.message, true));
});
async function refreshList() {
  if (page() === "jobs") await jobs();
  if (page() === "applications") await applications();
}
async function refresh() {
  await poll();
  await refreshList();
}

function card(item) {
  const initials = (item.company || "?").trim().split(/\s+/).slice(0,2).map(t=>t[0]).join("").toUpperCase();
  const skills = item.score_details?.matched_skills || [];
  const score = Math.round(item.fit_score);
  return `<button data-id="${item.id}" class="job">
    <span aria-hidden="true" class="tile t${initials.charCodeAt(0)%4}">${esc(initials)}</span>
    <span><strong>${esc(item.title)}</strong>
      <span class="meta">${esc([item.company,item.location,posted(item.posted_at)].filter(Boolean).join(" · "))}</span>
      <span class="actions">${chips(skills.slice(0,5))}
      ${item.resume_version_id?'<span class="chip ready">CV ready</span>':""}</span>
    </span>
    <span class="${item.recommended?"badge":"chip"}">${score}/100 fit</span>
    <span aria-hidden="true" class="arrow">›</span></button>`;
}

async function jobs() {
  const ticket = ++query;
  const scope = $("#scope").value, age = +$("#age").value, search = $("#search").value;
  const params = new URLSearchParams({scope, search, max_age_hours:age, include_undated:!age, limit:size+1, offset});
  const rows = await api("/jobs/recommended?" + params);
  if (query !== ticket) return;
  if (offset && !rows.length) { offset = 0; return jobs(); }
  const filtered = age || search;
  const message = filtered ? "Try a wider date range or a different search." :
    scope === "matches" ? "See Applications for previous attempts, or check the scores and missing requirements on saved jobs." :
    scope === "skipped" ? "Jobs you skip can be restored here." : "Start a search or add a job from a posting.";
  $("#results").innerHTML = rows.length ? rows.slice(0,size).map(card).join("") :
    `<div class="empty"><h2>${scope==="matches"?"No matches waiting":"No jobs here"}</h2><p>${message}</p>
    ${filtered || scope==="matches"?`<button id="reset">${filtered?"Clear filters":"Browse saved jobs"}</button>`:""}</div>`;
  if ($("#reset")) bind("#reset", () => {
    if (!filtered) $("#scope").value="open";
    $("#age").value="0";
    $("#search").value="";
    return jobs();
  });
  for (const button of all(".job")) bind(button,()=>openJob(+button.dataset.id));
  $("#pages").innerHTML = offset || rows.length > size ? `<button id="prev" ${offset?"":"disabled"}>Previous</button>
    <span>Page ${offset/size+1}</span>
    <button id="next" ${rows.length>size?"":"disabled"}>Next</button>` : "";
  for (const button of all("#pages button")) bind(button,async()=>{
    offset += button.id==="next" ? size : -size;
    await jobs();
    $("#scope").focus();
  });
}

function downloads(version) {
  return `<div class="actions"><a href="/jobs/resume-download/${version.id}" download>Download CV</a>
    ${version.has_letter?`<a href="/jobs/cover-letter/${version.id}" download>Download letter</a>`:""}
    <small>${when(version.generated_at)}</small></div>`;
}

async function openJob(id) {
  const path = "/jobs/" + id;
  const [item,files] = await Promise.all([api(path),api(path+"/resumes")]);
  const versions = files.filter(v=>v.compiled);
  const score = item.score_details || {};
  const open = ["scored","queued","new"].includes(item.status);
  modal(item.title, `<div class="row"><p>${esc([item.company,item.location,item.source].filter(Boolean).join(" · "))}</p>
    ${external(item.url,"Open posting")}</div>
    <div class="entry">
      <h3>${Math.round(item.fit_score)}/100 fit · ${posted(item.posted_at)}</h3>
      <div class="actions">${chips(score.matched_skills||[])}</div>
      <p>${esc(score.reasoning || (score.gaps||[]).join(". "))}</p>
    </div>
    <details><summary>Job description</summary><div class="pre">${esc(item.description_raw)}</div></details>
    ${versions.length ? downloads(versions[0]) : ""}
    ${versions.length>1?`<details><summary>Earlier versions (${versions.length-1})</summary>
      ${versions.slice(1).map(downloads).join("")}</details>`:""}
    <div class="actions">
      ${state.verified?`<button class="primary" id="build">${versions.length?"Rebuild CV and letter":"Build CV and letter"}</button>`:
        '<a href="#cv" class="btn primary">Confirm your profile in My CV</a>'}
      <button id="reach">Outreach</button>
    </div>
    <div id="packet" class="stack" hidden></div>
    <div class="actions">
      ${open ? '<button id="manual">Mark as applied</button><button id="skip">Skip job</button>' : ""}
      ${item.status==="skipped"?'<button id="restore">Restore job</button>':""}
    </div>`);
  if ($("#build")) bind("#build", async () => {
    const output = $("#packet");
    output.hidden = false;
    await buildPacket({job_id:id}, output);
    if (output.isConnected) $("#build").hidden = true;
    await refreshList();
  });
  bind("#reach",()=>outreach(id,()=>openJob(id)));
  async function change(endpoint, data, message) {
    await api(path+endpoint,data);
    $("dialog").close();
    notify(message);
    await refresh();
  }
  if (open) {
    bind("#manual",()=>change("/mark-applied",{},"Added to Applications. No form was sent."));
    bind("#skip",()=>change("/status",{status:"skipped"},"Moved to Skipped."));
  }
  if ($("#restore")) bind("#restore", async()=>{
    await api(path+"/status",{status:"new"});
    await api("/jobs/score",{});
    $("dialog").close();
    await refresh();
    notify("Job restored and ranked.");
  });
}

function addJob() {
  modal("Add a job",`<form id="import">
    ${field("url","Posting URL","","type=url required")}
    <div class="pair">${field("title","Job title","","required")}${field("company","Company","","required")}
    ${field("location","Location")}${field("posted","Posted on (optional)","","type=date")}</div>
    ${area("description","Job description","",7,"required")}
    <button class="primary">Save and score</button></form>`);
  bind("#import",async e=>{
    const data = Object.fromEntries(new FormData(e.target));
    if (!data.posted) data.posted = null;
    const result = await api("/worker/import",data);
    await refresh();
    await openJob(result.job_id);
    notify(result.created?"Job added.":"This job was already saved.");
  },"submit");
}

function application(row) {
  const pending = row.status === "pending_review";
  const note = row.platform_response_notes || "";
  const reason = /verification/i.test(note) ? "Verify on portal" :
    /unconfirmed|interrupted/i.test(note) ? "Check for receipt" :
    /Workday session/i.test(note) ? "Sign in to Workday" : "Check form";
  const manual = row.platform_response_notes?.startsWith("Marked applied manually");
  return `<article class="panel stack">
    <div class="row"><div><h3>${esc(row.title)}</h3><p>${esc(row.company)} · ${esc(row.platform)}</p></div>
    <span class="${pending?"chip":"badge"}">${pending?reason:esc(row.status.replaceAll("_"," "))}</span></div>
    <p>${when(row.submitted_at)} ${esc(row.platform_response_notes)}</p>
    <div class="actions"><button data-job="${row.job_id}">View job</button>
      ${row.latest_draft_id?`<a href="/jobs/resume-download/${row.latest_draft_id}" download>Latest draft CV</a>`:""}
      ${row.resume_version_id?`<a href="/jobs/resume-download/${row.resume_version_id}" download>${pending?"Original attempt CV":"Application CV"}</a>`:""}
      ${manual?`<button data-undo="${row.job_id}">Undo manual entry</button>`:""}
      ${external(row.url,"Open portal")}</div>
    ${pending?`<p>Check your email and the employer portal first. You can record the outcome between searches without stopping auto-apply.</p>
      <div class="actions">${[["submitted","Was submitted"],["retry","Wasn’t sent · allow retry"],["skip","Wasn’t sent · skip"]].map(
        ([value,label])=>`<button data-record="${row.id}" data-decision="${value}">${label}</button>`).join("")}</div>`:""}
  </article>`;
}

async function applications() {
  const rows = await api("/applications");
  rows.sort((a,b)=>Number(b.status==="pending_review")-Number(a.status==="pending_review"));
  $("#applications").innerHTML = `<div class="heading"><h1>Applications</h1>
    <p>${rows.filter(r=>r.status==="submitted").length} recorded · ${rows.filter(r=>r.status==="pending_review").length} need review</p></div>
    <div class="stack">${rows.length?rows.map(application).join(""):`<div class="empty">
      <h2>No applications yet</h2><p>After applying on an employer’s site, open the job here and select Mark as applied. Auto-apply attempts appear here too.</p>
      <a class="btn" href="#jobs">View jobs</a></div>`}</div>`;
  for (const b of all("[data-job]")) bind(b,()=>openJob(+b.dataset.job));
  for (const b of all("[data-undo]")) bind(b,async()=>{
    if (!confirm("Remove this manual record? The job can become eligible for auto-apply again.")) return;
    await api(`/jobs/${b.dataset.undo}/unmark-applied`,{});
    await refresh();
  });
  for (const b of all("[data-record]")) bind(b,async()=>{
    if (!confirm("Have you verified this on the portal? Record “"+b.textContent+"”?")) return;
    await api(`/applications/${b.dataset.record}/resolve`,{decision:b.dataset.decision,verified_on_portal:true});
    await refresh();
  });
}

async function navigate() {
  if ($("dialog").open) $("dialog").close();
  const current = page();
  for (const link of all("nav a")) {
    const active = link.hash==="#"+current;
    if (active) {
      link.setAttribute("aria-current","page");
      document.title = link.textContent+" · jobctl";
    } else link.removeAttribute("aria-current");
    $(link.hash).hidden = !active;
  }
  if (current==="cv") await showProfile(refresh);
  else await refreshList();
  if (location.hash==="#settings") {
    history.replaceState(null,"","#jobs");
    await settings(refresh);
  }
  window.scrollTo(0,0);
}

$("#age").innerHTML = ageOptions(0);
bind("#close",()=>$("dialog").close());
bind("#settings",()=>settings(refresh));
bind("#add",addJob);
for (const selector of ["#scope","#age"]) bind(selector,()=>{offset=0;return jobs();},"change");
let delay;
$("#search").oninput = () => {
  clearTimeout(delay);
  offset = 0;
  delay = setTimeout(()=>jobs().catch(e=>notify(e.message,true)),220);
};
bind(window,navigate,"hashchange");
await poll();
await navigate().catch(e=>notify(e.message,true));
setInterval(()=>{if (!document.hidden) poll();},6000);
document.addEventListener("visibilitychange",()=>{if (!document.hidden) poll();});
