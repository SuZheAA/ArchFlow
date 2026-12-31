import {defineComponent, onBeforeUnmount, onMounted, ref, type PropType} from "vue";

export type Asset = {
  project_id:string; asset_id:string; filename:string; role:string; sha256:string;
  rights:{local_use:string; authorization_ref:string; revoked_at:string|null; expires_at:string|null};
};

const unavailable = "预览暂时不可用，请重新读取。";
const options = {cache:"no-store",redirect:"error"} as const;

// 只合并同一项目中已解码、尚未发起核查的请求，绝不复用在途或上次结果。
export function projectCheck(root:string) {
  type Reader = {signal:AbortSignal; accept:(items:Map<string,Asset>)=>void; reject:(error:unknown)=>void};
  let pending:Reader[] = [];
  async function flush() {
    const readers = pending.filter(r=>!r.signal.aborted);
    pending = [];
    if (!readers.length) return;
    const controller = new AbortController();
    const cancel = ()=>{if (readers.every(r=>r.signal.aborted)) controller.abort();};
    for (const r of readers) r.signal.addEventListener("abort",cancel);
    try {
      const response = await fetch(root+"/assets",{...options,signal:controller.signal});
      if (!response.ok) throw response.status;
      const rows:Asset[] = await response.json();
      const items = new Map(rows.map(a=>[a.asset_id,a]));
      if (items.size!==rows.length) throw Error();
      for (const r of readers) r.accept(items);
    } catch (e) {
      for (const r of readers) r.reject(e);
    } finally {
      for (const r of readers) r.signal.removeEventListener("abort",cancel);
    }
  }
  return (signal:AbortSignal)=>new Promise<Map<string,Asset>>((accept,reject)=>{
    // 单个视图立即结束等待，其他视图仍可使用共享请求。
    const abort = ()=>reject(signal.reason);
    if (signal.aborted) return abort();
    signal.addEventListener("abort",abort,{once:true});
    const detach = ()=>signal.removeEventListener("abort",abort);
    if (!pending.length) window.setTimeout(flush,16);
    pending.push({signal,
      accept(items) {detach();accept(items);},
      reject(error) {detach();reject(error);}
    });
  });
}

export default defineComponent({
  props:{
    root:{type:String,required:true},asset:{type:Object as PropType<Asset>,required:true},
    check:{type:Function as PropType<ReturnType<typeof projectCheck>>,required:true},
    messages:{type:Object as PropType<Record<string,string>>,required:true},thumb:Boolean
  },
  emits:["denied","retry"],
  setup({asset,root,thumb,messages,check},{emit}) {
    const image = ref<HTMLImageElement>(), ready = ref(false), error = ref("");
    const controller = new AbortController(), {signal} = controller;
    const id = asset.asset_id, path = root+"/assets/"+id;
    const {rights} = asset;
    const start = Date.now(), tick = performance.now();
    const expiry = rights.expires_at===null ? Infinity : Date.parse(rights.expires_at);
    let url = "", timer = 0;
    function stop() {
      controller.abort();
      clearTimeout(timer);
      ready.value = false;
      image.value?.removeAttribute("src");
      if (url) URL.revokeObjectURL(url);
      url = "";
    }
    function fail(text:string) {
      if (signal.aborted) return;
      stop();
      error.value = text;
      if (text===messages.AUTH_DENIED) emit("denied");
    }
    function live() {
      if (signal.aborted) return false;
      const now = Math.max(Date.now(),start+(performance.now()-tick));
      if (root!=="/api/projects/"+asset.project_id || rights.local_use!=="allowed" ||
          !rights.authorization_ref?.trim() || rights.revoked_at!==null || !(expiry>now)) {
        fail(messages.AUTH_DENIED);
        return false;
      }
      const until = Math.min(expiry,ready.value ? Infinity : start+30000);
      if (now>=until) {
        fail("预览读取超时，请重新读取。");
        return false;
      }
      clearTimeout(timer);
      if (Number.isFinite(until)) timer = window.setTimeout(live,Math.min(2147483647,Math.ceil(until-now)));
      return true;
    }
    function leave() {fail(unavailable);}
    onBeforeUnmount(()=>{
      document.removeEventListener("visibilitychange",live);
      window.removeEventListener("pagehide",leave);
      stop();
    });
    onMounted(async ()=>{
      document.addEventListener("visibilitychange",live);
      window.addEventListener("pagehide",leave);
      if (!live()) return;
      try {
        const response = await fetch(path+"/preview/"+(thumb?"thumb":"full"),{...options,signal});
        if (!live()) return;
        if (response.status===403) return fail(messages.AUTH_DENIED);
        if (!response.ok) {
          const code = (await response.json().catch(()=>null))?.detail;
          if (!live()) return;
          return fail(code==="PREVIEW_FAILED" ? "预览编码失败，请重新读取。" :
            typeof code==="string" && Object.hasOwn(messages,code) ? messages[code] : unavailable);
        }
        if (response.headers.get("X-Original-Id")!==id ||
            response.headers.get("X-Original-SHA256")!==asset.sha256) return fail(messages.DIGEST_MISMATCH);
        const blob = await response.blob();
        if (!live()) return;
        if (blob.type!=="image/png") return fail(unavailable);
        const img = image.value!;
        img.src = url = URL.createObjectURL(blob);
        await img.decode();
        if (!live()) return;
        const current = (await check(signal)).get(id);
        if (!live()) return;
        if (!current || current.project_id!==asset.project_id || current.role!==asset.role ||
            current.sha256!==asset.sha256 || current.rights?.revoked_at!==null ||
            current.rights.local_use!=="allowed" || current.rights.expires_at!==rights.expires_at ||
            current.rights.authorization_ref!==rights.authorization_ref) return fail(messages.AUTH_DENIED);
        ready.value = true;
        live();
      } catch (e) {if (live()) fail(e===403 ? messages.AUTH_DENIED : unavailable);}
    });
    return {image,ready,error,path};
  },
  template:`
    <img v-if="!error" v-show="ready" ref="image" :class="{full:ready&&!thumb}" :alt="thumb?'':'原尺寸视图'">
    <template v-if="!thumb">
      <p v-if="ready"><a :href="path" :download="asset.filename">下载原始字节</a></p>
      <template v-else-if="error">
        <p role="alert">{{error}}</p>
        <button @click="$emit('retry')">重新读取</button>
      </template>
      <p v-else role="status">正在读取预览…</p>
    </template>
    <small v-else-if="error">缩略图不可用，请刷新</small>`
});
