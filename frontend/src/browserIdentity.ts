type BrowserIdentity = {visitor_id:string;visitor_proof:string;fingerprint:string}
async function digest(text:string) {
  const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text))
  return [...new Uint8Array(bytes)].map(b=>b.toString(16).padStart(2,'0')).join('')
}
function randomSecret() {
  return [...crypto.getRandomValues(new Uint8Array(32))].map(b=>b.toString(16).padStart(2,'0')).join('')
}
async function prepare():Promise<BrowserIdentity> {
  let fingerprint=localStorage.getItem('browserFingerprint')
  if (!fingerprint) {
    const canvas=document.createElement('canvas');canvas.width=220;canvas.height=30
    const context=canvas.getContext('2d')
    if(context) {context.font='16px Arial';context.fillText('AgentServe browser identity',2,20)}
    fingerprint=await digest(JSON.stringify({ua:navigator.userAgent,platform:navigator.platform,
      language:navigator.language,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,
      colorDepth:screen.colorDepth,cores:navigator.hardwareConcurrency,canvas:canvas.toDataURL()}))
    localStorage.setItem('browserFingerprint',fingerprint)
  }
  let visitor=localStorage.getItem('visitorId')
  if (!visitor) {
    const seed=localStorage.getItem('browserIdentitySeed') || randomSecret()
    localStorage.setItem('browserIdentitySeed',seed)
    const hex=(await digest(fingerprint+':'+seed)).slice(0,32)
    visitor=`${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`
    localStorage.setItem('visitorId',visitor)
  }
  const proof=localStorage.getItem('visitorProof') || randomSecret()
  localStorage.setItem('visitorProof',proof)
  return {visitor_id:visitor,visitor_proof:proof,fingerprint}
}
export async function withBrowserIdentity<T>(action:(identity:BrowserIdentity)=>Promise<T>):Promise<T> {
  // Serialize across tabs as well as within this component to avoid two first visits.
  const run=async()=>action(await prepare())
  return navigator.locks ? navigator.locks.request('agentserve-browser-identity',run) : run()
}
