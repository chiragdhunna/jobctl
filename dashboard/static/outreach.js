import { $, all, api, area, bind, esc, field, modal, notify, external, opt, aiOption, when } from "./ui.js";

const channels = {email:"Email",linkedin_connection:"Connection note",linkedin_message:"LinkedIn message"};
function leads(data) {
  const names = data.people.map(p=>p.name+" · "+p.title);
  return [...names,...data.emails,...data.linkedin].map(t=>`<p>${esc(t)}</p>`).join("") ||
    "<p>No public contact details found.</p>";
}

export async function outreach(id, back) {
  const base = "/outreach/" + id;
  const data = await api(base);
  const c = data.contact || {};
  modal("Outreach", `<div class="row"><button id="back" class="quiet">‹ ${esc(data.company)}</button>
    ${external(data.search,"Find recruiters on LinkedIn")}</div>
    <p>${esc(data.title)} · ${esc(c.name || c.email || "No contact selected")}</p>
    <details><summary>Recruiter details</summary>
      <form id="contact">
        <p>Check that the person, profile and email belong together.</p>
        <div id="leads">${leads(data.leads)}</div>
        <button type="button" id="scan">Check the public posting</button>
        <div class="pair">${field("name","Name",c.name)}${field("title","Title",c.title)}</div>
        ${field("email","Email",c.email,"type=email")}${field("linkedin_url","LinkedIn profile",c.linkedin_url,"type=url")}
        <button>Save contact</button>
      </form>
    </details>
    <details><summary>Personalize the message</summary><div class="stack">
      ${area("notes","Context about the recruiter","",3,"maxlength=1000")}
      ${area("template","Local template",data.template,7,"maxlength=4000")}
      <small>Fields include {first_name}, {company}, {role}, {intro}, {proof}, {skills}, {context}, {contact_title} and {name}.</small>
      <button id="save-template">Save as default template</button>
      ${aiOption.replace('id="ai"','id="write-ai"')}
    </div></details>
    <button class="primary" id="draft">${data.drafts.length?"Prepare new drafts":"Prepare drafts"}</button>
    <small>Drafts stay on this device until you copy them or explicitly use Gmail.</small>
    <div id="messages" class="stack"></div>`);
  bind("#back",back);
  bind("#scan",async()=>{ $("#leads").innerHTML = leads(await api(base+"/scan",{})); });
  bind("#contact",async e=>{
    await api(base+"/contact",Object.fromEntries(new FormData(e.target)),"PUT");
    await outreach(id,back);
    notify("Contact saved. Review or regenerate previous drafts.");
  },"submit");
  bind("#save-template",async()=>{
    const result = await api("/outreach/templates/default",{template:$("#template").value},"PUT");
    $("#template").value=result.template;
    notify("Template saved.");
  });
  bind("#draft",async()=>{
    const ai = $("#write-ai").checked;
    const result = await api(base+"/regenerate",{use_ai:ai,notes:$("#notes").value,template:ai?"":$("#template").value});
    await outreach(id,back);
    notify("Drafts ready · "+result.method);
  });
  if (!data.drafts.length) return;
  const drafts = data.drafts;
  $("#messages").innerHTML = `<label>Saved messages<select id="channel">${drafts.map((d,i)=>
    opt(i,`${channels[d.channel]} · ${when(d.generated_at)} · ${d.status.replaceAll("_"," ")}`,
      i===drafts.findIndex(d=>d.channel==="email"))).join("")}</select></label>
    <div id="editor" class="stack"></div>`;

  function render() {
    const d = drafts[+$("#channel").value];
    const path = base+"/draft/"+d.id;
    const email = d.channel==="email";
    const editable = ["draft","edited","needs_owner_input"].includes(d.status);
    const attr = editable ? "" : "readonly";
    $("#editor").innerHTML = `${email ? area("subject","Subject",d.subject,1,attr) : external(c.linkedin_url,"View LinkedIn profile")}
      ${area("body","Message",d.draft_text,8,attr)}
      <div class="actions">
        ${editable?'<button id="save">Save edits</button>':""}
        ${editable || ["delivery_uncertain","gmail_drafted"].includes(d.status)?'<button id="sent">Mark sent manually</button>':""}
        ${editable || d.status==="delivery_uncertain"?'<button id="discard">Skip draft</button>':""}
      </div>
      ${email && editable?'<button id="gmail">Review for Gmail</button><div id="delivery" class="stack"></div>':""}`;
    async function update(url,payload) {
      const updated = await api(path+url,payload,"PUT");
      Object.assign(d,updated);
      $("#channel").selectedOptions[0].textContent = `${channels[d.channel]} · ${when(d.generated_at)} · ${d.status}`;
      render();
      notify("Draft updated.");
    }
    if (editable) bind("#save",()=>update("",{draft_text:$("#body").value,...(email?{subject:$("#subject").value}:{})}));
    if ($("#sent")) bind("#sent",()=>update("/mark-sent",{}));
    if ($("#discard")) bind("#discard",()=>update("/skip",{}));
    if ($("#gmail")) bind("#gmail",async()=>{
      if (d.draft_text!==$("#body").value || d.subject!==$("#subject").value || d.status==="needs_owner_input")
        throw Error("Save your reviewed edits first.");
      if (!c.email) throw Error("Save the recipient email in Recruiter details first.");
      const container = $("#delivery");
      const g = await api("/outreach/gmail/status");
      if (!g.connected) throw Error("Connect Gmail locally with python -m backend.outreach.gmail connect.");
      container.innerHTML = `<p>From ${esc(g.sender)} to ${esc(c.email)}</p>
        <div class="actions"><button data-confirm="CREATE GMAIL DRAFT">Create Gmail draft</button>
        ${g.allow_send?'<button class="danger" data-confirm="SEND EMAIL">Send this email now</button>':""}</div>`;
      for (const b of all("#delivery button")) bind(b,async()=>{
        if ($("#body").value!==d.draft_text || $("#subject").value!==d.subject ||
            $("#email").value!==c.email) throw Error("Save your changes and review again.");
        if (!confirm(`${b.textContent}?\nFrom ${g.sender}\nTo ${c.email}\n\n${d.subject}\n\n${d.draft_text}`)) return;
        const updated = await api(path+"/gmail",{confirm:b.dataset.confirm,sender:g.sender,
          recipient:c.email,subject:d.subject,body:d.draft_text});
        Object.assign(d,updated);
        await outreach(id,back);
        notify(d.status==="sent"?"Email sent.":"Draft created in Gmail.");
      });
    });
  }
  bind("#channel",render,"change");
  render();
}
