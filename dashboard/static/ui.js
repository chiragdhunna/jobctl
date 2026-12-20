export const $ = selector => document.querySelector(selector);
export const all = selector => [...document.querySelectorAll(selector)];
export const esc = value => String(value ?? "").replace(/[&<>"']/g, ch =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[ch]);
export const when = stamp => stamp ? new Date(stamp + "Z").toLocaleString(undefined, {
  month:"short", day:"numeric", hour:"numeric", minute:"2-digit"
}) : "";
export const posted = stamp => stamp ? new Date(stamp + "Z").toLocaleDateString(undefined, {
  month:"short", day:"numeric", year:"numeric"
}) : "Date unknown";
export const chips = items => items.map(s => `<span class="chip">${esc(s)}</span>`).join("");
export const opt = (value, name, selected) =>
  `<option value="${esc(value)}" ${selected ? "selected" : ""}>${esc(name)}</option>`;
export const check = (id, label, checked=false) =>
  `<label class="check"><input type="checkbox" id="${id}" ${checked?"checked":""}>${esc(label)}</label>`;
export const field = (id, label, value="", attrs="") =>
  `<label>${esc(label)}<input id="${id}" name="${id}" value="${esc(value)}" ${attrs}></label>`;
export const area = (id, label, value="", rows=4, attrs="") =>
  `<label>${esc(label)}<textarea id="${id}" name="${id}" rows="${rows}" ${attrs}>${esc(value)}</textarea></label>`;
export const external = (url,label) => /^https:\/\/[^/\s]/i.test(url || "") ?
  `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>` : "";
export const aiOption = check("ai","Use the configured AI provider for this request") +
  '<small>Off by default. Turning this on may share profile and posting details with a hosted provider.</small>';

export async function api(path, data, method) {
  const options = {method:method || (data === undefined ? "GET" : "POST")};
  if (data instanceof FormData) options.body = data;
  else if (data !== undefined) {
    options.headers = {"Content-Type":"application/json"};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    const reason = result?.detail;
    throw Error(Array.isArray(reason) ? reason.map(e => e.loc.slice(1).join(" ") + " " + e.msg).join(". ") :
      reason || `Request failed (${response.status}). Check the server log.`);
  }
  return result;
}

let timer;
export function notify(message, error=false) {
  const box = $("dialog").open ? $("#notice") : $("#toast");
  clearTimeout(timer);
  box.textContent = message;
  box.hidden = false;
  box.className = error ? "error" : "";
  timer = setTimeout(() => box.hidden = true, error ? 9000 : 4000);
}

export function modal(title, html) {
  $("#dialog-title").textContent = title;
  $("#notice").hidden = $("#toast").hidden = true;
  $("#content").innerHTML = html;
  const dialog = $("dialog");
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}

export function bind(element, action, event="click") {
  const el = typeof element === "string" ? $(element) : element;
  el.addEventListener(event, async e => {
    if (event === "submit") e.preventDefault();
    const button = e.submitter || (el.tagName === "BUTTON" ? el : null);
    if (button) button.disabled = true;
    try { await action(e); }
    catch (error) { notify(error.message, true); }
    finally { if (button) button.disabled = false; }
  });
}

function cvReview(review) {
  if (!review) return "";
  const line = (label, items, warn=false) => items.length ?
    `<div><strong class="${warn?"danger":""}">${label}</strong><p>${esc(items.join(", "))}</p></div>` : "";
  const years = review.requested_years;
  const time = review.months ? `${review.months} months of dated professional experience` :
    "No complete professional date ranges";
  return `<div class="entry">
    <strong>CV evidence check</strong>
    <div>${esc(time)}${review.profile_dates?" in your saved profile":""}${years ? ` · Posting mentions ${esc(years)}+ years` : ""}</div>
    ${review.summary_adjusted ? "<p>Removed an experience claim that the dates on this page could not support.</p>" : ""}
    ${line("Check these minimum qualifications",review.missing,true)}
    ${line("Saved evidence missing from this CV",review.omitted,true)}
    ${line("Shown in experience or projects",review.demonstrated)}
    ${line("Listed without a work or project example",[...review.listed,...review.skills_only])}
    <details><summary>Review topics and other gaps</summary>
      <div class="stack">
        ${line("Topics in work and project examples",review.examples)}
        ${line("Topics mentioned elsewhere on the page",review.listed_topics)}
        ${line("Topics without a match",review.uncovered_topics)}
        ${line("Preferred skills without evidence",review.preferred)}
        ${line("Other terms or alternatives without evidence",review.other)}
        <small>${esc(review.impact_bullets)} bullets with measurable results. Months count once, excluding internships and apprenticeships. Local keyword checks can miss context and alternative qualifications. Verify the posting before relying on them.</small>
      </div>
    </details>
  </div>`;
}

export async function buildPacket(payload, target) {
  target.textContent = "Building your documents…";
  try {
    const packet = await api("/studio/packet", payload);
    const choices = packet.selection;
    const selected = choices.master ? [] : [["Experience", choices.positions], ["Projects", choices.projects], ["Certifications", choices.certifications]];
    const missing = selected.slice(1).filter(([,items])=>items.length<2).map(([label])=>label.toLowerCase());
    target.innerHTML = `<div class="actions"><a class="btn primary" download="CV.pdf">Download CV</a>
      ${packet.letter_base64 ? '<a class="btn" download="Cover-letter.pdf">Download letter</a>' : ""}</div>
      <div class="entry"><strong>${choices.master?"Master PDF · Skills only":"Selected for this CV"}</strong>
      ${choices.master ? `<p>${choices.added.length?"Added "+esc(choices.added.join(", "))+" to Skills.":"Original PDF unchanged."} Kept all ${esc(choices.links)} links and all original skills.</p>
        ${choices.skipped.length?`<p>Could not fit or safely place ${esc(choices.skipped.join(", "))}. Review your master PDF.</p>`:""}
        <details><summary>Skills on this page</summary>${Object.entries(choices.skills).map(([k,v])=>`<p><strong>${esc(k)}</strong> ${esc(v.join(", "))}</p>`).join("")}</details>`:""}
      ${selected.map(([label,items])=>`<div><small>${label}</small><div class="actions">${items.length?chips(items):"No match"}</div></div>`).join("")}
      ${missing.length?`<p>Fewer than two matching ${missing.join(" and ")}. Add relevant entries in My CV if available.</p>`:""}
      <small>${esc(packet.method)} · ${esc(packet.matched_skills.join(", ") || "Review the match before using these files.")}</small></div>
      ${cvReview(packet.review)}
      <details><summary>Review CV text</summary><div class="pre">${esc(packet.text)}</div></details>
      <details><summary>Review letter</summary><div class="pre">${esc(packet.cover_letter)}</div></details>
      <details><summary>Prompt for ChatGPT or Claude</summary>
      ${area("prompt","Review for private details before copying",packet.review_prompt,6,"readonly")}</details>`;
    for (const [index, link] of target.querySelectorAll("a").entries()) {
      link.href = "data:application/pdf;base64," + (index ? packet.letter_base64 : packet.pdf_base64);
    }
    target.scrollIntoView({block:"nearest"});
  } catch (e) {
    target.textContent = "";
    throw e;
  }
}
