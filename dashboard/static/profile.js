import { $, all, api, area, bind, buildPacket, chips, esc, external, field, modal, notify, opt, check, aiOption } from "./ui.js";
import { state } from "./activity.js";

const labels = {
  name:"Full name",first_name:"First name",last_name:"Last name",email:"Email",phone:"Phone",
  location:"Location",city:"City",country:"Country",postal_code:"Postal code",headline:"Headline",
  summary:"Summary",notice_period:"Notice period",expected_salary_lpa:"Expected salary (LPA)",
  willing_to_relocate:"Willing to relocate?",remote_ok:"Open to remote work?",
  work_authorization:"Work authorization",certifications:"Certifications (one per line)"
};
const lists = {
  skills:["Skill group", {key:"Category", value:"Skills (one per line)"}],
  experience:["Position", {company:"Company",title:"Title",start:"Start (YYYY-MM)",end:"End (YYYY-MM or Present)",location:"Location",highlights:"Highlights (one per line)"}],
  projects:["Project",{name:"Project name",tech:"Technologies (one per line)",description:"Description",link:"Project link"}],
  education:["Qualification",{institution:"Institution",degree:"Degree",location:"Location",start:"Start",end:"End",details:"Details"}],
  links:["Link",{key:"Site (linkedin, github, portfolio)",value:"URL"}],
  answers:["Answer",{key:"Exact screening question",value:"Your answer"}]
};
const lines = value => value.split("\n").map(s=>s.trim()).filter(Boolean);
const inputs = (p, keys) => keys.split(" ").map(k=>field(k,labels[k],p[k])).join("");
const section = (label,html) => `<details><summary>${label}</summary><div class="stack">${html}</div></details>`;
let seq = 0;
function entry(group, values={}) {
  const [label, keys] = lists[group];
  const fields = Object.entries(keys).map(([key, name]) => {
    const val = values[key] ?? "";
    const attr = `data-key="${key}"`;
    const id = "value"+seq++;
    return ["highlights","tech","description"].includes(key) || (key==="value" && group!=="links")
      ? area(id, name, Array.isArray(val)?val.join("\n"):val, 3, attr)
      : field(id,name,val,attr);
  });
  return `<div class="entry">${fields.join("")}<button type="button" data-remove>Remove ${label.toLowerCase()}</button></div>`;
}

function list(p,key,title) {
  const rows = Array.isArray(p[key]) ? p[key] : Object.entries(p[key]).map(([key,value])=>({key,value}));
  return section(title+" ("+rows.length+")",`<div class="stack" id="list-${key}">${rows.map(v=>entry(key,v)).join("")}</div>
    <button type="button" data-add="${key}">Add ${lists[key][0].toLowerCase()}</button>`);
}

function readList(key) {
  const rows = all("#list-"+key+" .entry").map(row=>Object.fromEntries(
    [...row.querySelectorAll("[data-key]")].map(input=>{
      const k = input.dataset.key;
      return [k, ["highlights","tech"].includes(k) || (key==="skills" && k==="value") ? lines(input.value) : input.value.trim()];
    })));
  if (!("key" in lists[key][1])) return rows;
  const keys = rows.map(v=>v.key.toLowerCase());
  if (keys.includes("") || new Set(keys).size!==keys.length) throw Error("Enter distinct labels for "+key+".");
  return Object.fromEntries(rows.map(({key,value})=>[key,value]));
}

function edit(p,refresh) {
  const pref = p.preferences;
  modal("Your profile", `<form id="profile">
    <p>Enter only facts you can confirm. Blank answers stay unknown.</p>
    ${section("Import a résumé for review",`<label>Text PDF or TXT, up to 3 MB<input type="file" id="file" accept=".txt,.pdf"></label>
      <button type="button" id="read">Read file locally</button><div id="preview"></div>`)}
    ${section("Contact and summary",`<div class="pair">${inputs(p,"name first_name last_name email phone location city country postal_code headline")}</div>
      ${area("summary","Summary",p.summary)}`)}
    ${list(p,"skills","Skills")}${list(p,"experience","Work experience")}${list(p,"projects","Projects")}
    ${list(p,"education","Education")}${section("Certifications",area("certifications",labels.certifications,p.certifications.join("\n")))}
    ${list(p,"links","Public links")}
    ${section("Job preferences",`${inputs(p,"work_authorization")}<div class="pair">
      ${inputs(pref,"notice_period")}${field("expected_salary_lpa",labels.expected_salary_lpa,pref.expected_salary_lpa,'type="number" step="any" min="0"')}
      ${["remote_ok","willing_to_relocate"].map(k=>`<label>${labels[k]}<select id="${k}">
        ${opt("","Unspecified",pref[k]===null)}${opt("yes","Yes",pref[k]===true)}${opt("no","No",pref[k]===false)}
        </select></label>`).join("")}</div>`)}
    ${list(p,"answers","Private screening answers")}
    ${check("verified","I confirm that these facts are accurate.",p.verified)}
    <button class="primary">Save profile</button>
  </form>`);
  const form = $("#profile");
  form.oninput = e => {
    if (!["verified","file"].includes(e.target.id)) $("#verified").checked = false;
  };
  form.onclick = e => {
    const button = e.target;
    if (button.hasAttribute("data-remove")) {
      button.closest(".entry").remove();
      $("#verified").checked = false;
    }
    const key = button.dataset.add;
    if (key) {
      const target = $("#list-"+key);
      target.insertAdjacentHTML("beforeend",entry(key));
      target.lastElementChild.querySelector("input").focus();
      $("#verified").checked = false;
    }
  };
  bind("#read",async()=>{
    if (!$("#file").files.length) throw Error("Choose a résumé to preview.");
    const data = new FormData();
    data.append("file",$("#file").files[0]);
    const {text,suggestions} = await api("/studio/import",data);
    $("#preview").innerHTML = `<div class="stack"><p>Compare this text with your profile and edit the sections below. Nothing has been saved.</p>
      <div class="actions">${chips(Object.values(suggestions.skills).flat())}</div>
      <div class="pre">${esc(text)}</div><button id="use" type="button">Fill detected contact details</button></div>`;
    bind("#use",()=>{
      for (const key of ["email","phone"]) if (suggestions[key]) $("#"+key).value = suggestions[key];
      for (const [key,value] of Object.entries(suggestions.links)) {
        const existing = all("#list-links .entry").find(row=>row.querySelector("[data-key=key]").value===key);
        if (existing) existing.querySelector("[data-key=value]").value=value;
        else $("#list-links").insertAdjacentHTML("beforeend",entry("links",{key,value}));
      }
      $("#verified").checked = false;
      notify("Review the contact and link fields before saving.");
    });
  });
  bind(form,async()=>{
    if (state.running && state.mode==="live") throw Error("Stop auto-apply before editing your profile.");
    const data = structuredClone(p);
    for (const k of Object.keys(labels)) {
      const val = $("#"+k).value.trim();
      if (k==="certifications") data[k] = lines(val);
      else if (["remote_ok","willing_to_relocate"].includes(k)) data.preferences[k] = val ? val==="yes" : null;
      else if (k==="expected_salary_lpa") data.preferences[k] = val ? Number(val) : null;
      else if (k==="notice_period") data.preferences[k] = val;
      else data[k] = val;
    }
    for (const k of Object.keys(lists)) data[k]=readList(k);
    data.verified = $("#verified").checked;
    await api("/studio/profile", data, "PUT");
    $("dialog").close();
    notify("Profile saved. Updating your matches…");
    await showProfile(refresh);
    if (!state.running || state.stage==="waiting") await api("/jobs/score?refresh=true",{});
    await refresh();
  },"submit");
}

function boards() {
  modal("Job board profiles", `<form id="boards">
    <p>Copy these drafts to your profiles after review. No site is updated automatically.</p>
    <div class="grid">${["LinkedIn","Naukri","Indeed","Instahyre"].map(b=>check(b,b,b==="LinkedIn")).join("")}</div>
    ${field("target","Target role (optional)","","maxlength=120")}
    <button class="primary">Prepare profile text</button></form><div id="copy" class="stack"></div>`);
  bind("#boards",async()=>{
    const result = await api("/outreach/profiles/prepare",{
      boards:all("#boards input:checked").map(i=>i.id),target:$("#target").value
    });
    $("#copy").innerHTML = Object.entries(result).map(([name,value])=>`<h3>${external(value.url,name)}</h3>${
      Object.entries(value.fields).map(([key,v])=>area("copy"+seq++,key,v,4,"readonly")).join("")}`).join("");
  },"submit");
}

export async function showProfile(refresh) {
  const {profile:p,roles} = await api("/studio/profile");
  $("#cv").innerHTML = `<div class="heading"><h1>My CV</h1><p>Manage the facts used for matching, documents and answers.</p></div>
    <div class="stack">
      <div class="panel stack">
        <div class="row"><div><h2>${esc(p.name||"Set up your profile")}</h2>
        <p>${p.verified?"Confirmed":"Review required"} · ${Object.values(p.skills).flat().length} skills · ${p.projects.length} projects · ${p.experience.length} positions</p></div>
        <button id="edit" class="${p.verified?"":"primary"}">${p.verified?"Edit profile":"Review profile"}</button></div>
        ${roles.length?`<div class="actions"><strong>Top roles</strong>${chips(roles.slice(0,3).map(r=>r.role))}</div>
        ${section("Why these roles?",roles.map(r=>`<div><h3>${esc(r.role)}</h3><p>${esc(r.evidence.join(", "))}</p></div>`).join(""))}`:""}
      </div>
      <div class="panel stack">
        <h2>Tailor a one-page CV</h2>
        <p>Paste a job description, or open a match in Jobs to save the files with that job.</p>
        <form id="custom">
          <div class="pair">${field("role","Job title (optional)")}${field("employer","Company (optional)")}</div>
          ${area("jd","Job description","",6,"required maxlength=100000")}
          ${section("Optional AI ranking",aiOption)}
          <button class="primary" ${p.verified?"":"disabled"}>Build CV and letter</button>
          ${p.verified?"":"<p>Review and confirm your profile to build documents.</p>"}
        </form>
        <div id="output" class="stack" hidden></div>
      </div>
      <div class="actions"><button id="profiles">Draft job board profiles</button></div>
    </div>`;
  bind("#edit",()=>edit(p,refresh));
  bind("#profiles",boards);
  bind("#custom",()=>{
    const output = $("#output");
    output.hidden = false;
    return buildPacket({title:$("#role").value,company:$("#employer").value,description:$("#jd").value,use_ai:$("#ai").checked},output);
  },"submit");
}
