<script setup lang="ts">
// 系统 → 大模型设置: provider, address, model and key for chat, embedding and rerank.
// The saved key never comes back; only its last four characters are shown.
import { onMounted, reactive, ref } from "vue";
import { ElMessage } from "element-plus";
import type { AdminProps } from "../../domain/roles";
import { api } from "../../api";

const props = defineProps<AdminProps>();
const emit = defineEmits<{ error: [unknown] }>();
type Kind = "llm" | "embedding" | "rerank";
type Provider = { id: string; name: string; base_url: string; model: string; keyless: boolean };
type View = { provider: string; base_url: string; model: string; key: string; saved: boolean; dim?: number; mode?: string; providers: Provider[] };
const kinds: { id: Kind; title: string; hint: string }[] = [
  { id: "llm", title: "对话模型", hint: "回答买家、意图分类和 AI 切片使用。未配置时以演示模式运行，只从知识库摘取原文。" },
  { id: "embedding", title: "Embedding 向量模型", hint: "知识库向量检索使用。未配置时只用关键词检索。修改维度后需在知识库重建索引。" },
  { id: "rerank", title: "Rerank 重排模型", hint: "对检索结果重新排序，可选。" },
];
const views = ref<Record<Kind, View>>();
const forms = reactive<Record<Kind, { provider: string; base_url: string; model: string; api_key: string; dim: number }>>({
  llm: { provider: "", base_url: "", model: "", api_key: "", dim: 1024 },
  embedding: { provider: "", base_url: "", model: "", api_key: "", dim: 1024 },
  rerank: { provider: "", base_url: "", model: "", api_key: "", dim: 1024 },
});
const loading = ref(false);
const busy = ref<Kind | "">("");

function fill(data: Record<Kind, View>) {
  views.value = data;
  for (const k of kinds) {
    const v = data[k.id];
    Object.assign(forms[k.id], { provider: v.provider, base_url: v.base_url, model: v.model, api_key: "", dim: v.dim || 1024 });
  }
}
async function load() {
  loading.value = true;
  try { fill(await api<Record<Kind, View>>("/api/admin/ai-settings", "GET", undefined, props.token)); }
  catch (error) { emit("error", error); }
  finally { loading.value = false; }
}
function preset(kind: Kind) {
  return views.value?.[kind].providers.find((p) => p.id === forms[kind].provider);
}
function pick(kind: Kind) {
  const p = preset(kind);
  if (p) Object.assign(forms[kind], { base_url: p.base_url, model: p.model, api_key: "" });
}
function keepsKey(kind: Kind) {
  const v = views.value?.[kind];
  return v?.key && v.provider === forms[kind].provider;
}
async function save(kind: Kind, andTest = false) {
  if (busy.value) return;
  busy.value = kind;
  try {
    fill(await api<Record<Kind, View>>(`/api/admin/ai-settings/${kind}`, "PUT", forms[kind], props.token));
    if (andTest) {
      const result = await api<{ model: string }>(`/api/admin/ai-settings/${kind}/test`, "POST", {}, props.token);
      ElMessage.success(`连接正常 · ${result.model}`);
    } else ElMessage.success("已保存");
  } catch (error) { emit("error", error); }
  finally { busy.value = ""; }
}
onMounted(load);
</script>

<template>
  <div v-loading="loading" class="ai-settings">
    <el-alert type="info" :closable="false" show-icon
      title="Key 只保存在服务端数据库，页面只显示末 4 位。这里保存后立即生效，并覆盖 backend/.env 中的同名配置。" />
    <el-card v-for="k in kinds" :key="k.id" shadow="never">
      <template #header>
        {{ k.title }}
        <el-tag v-if="views?.[k.id].saved" size="small" type="success" style="margin-left: 8px">已保存</el-tag>
        <el-tag v-else-if="views?.[k.id].key" size="small" style="margin-left: 8px">来自 .env</el-tag>
        <el-tag v-else size="small" type="info" style="margin-left: 8px">未配置</el-tag>
      </template>
      <p class="muted">{{ k.hint }}</p>
      <el-form label-width="110px" style="max-width: 640px" @submit.prevent>
        <el-form-item label="服务商">
          <el-select v-model="forms[k.id].provider" @change="pick(k.id)">
            <el-option v-for="p in views?.[k.id].providers || []" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="接口地址">
          <el-input v-model.trim="forms[k.id].base_url" :placeholder="preset(k.id)?.base_url || 'https://example.com/v1'" />
        </el-form-item>
        <el-form-item label="模型名称">
          <el-input v-model.trim="forms[k.id].model" :placeholder="preset(k.id)?.model || '按服务商控制台填写'" />
        </el-form-item>
        <el-form-item v-if="k.id === 'embedding'" label="向量维度">
          <el-input-number v-model="forms.embedding.dim" :min="64" :max="8192" :step="256" />
        </el-form-item>
        <el-form-item v-if="!preset(k.id)?.keyless" label="API Key">
          <el-input v-model.trim="forms[k.id].api_key" type="password" show-password autocomplete="off"
            :placeholder="keepsKey(k.id) ? `已保存 ${views?.[k.id].key}，留空不修改` : '粘贴服务商控制台创建的 Key'" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="busy === k.id" @click="save(k.id)">保存</el-button>
          <el-button :disabled="!!busy" @click="save(k.id, true)">保存并测试</el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<style scoped>
.ai-settings { display: grid; gap: 16px; }
</style>
