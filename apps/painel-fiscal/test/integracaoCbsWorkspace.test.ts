// Integração CBS por workspace: garantias estruturais da tela que os testes de regra não alcançam.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const ler = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf-8');
const secao = ler('../src/components/apuracao/IntegracaoCbsSection.tsx');
const settings = ler('../src/pages/SettingsPage.tsx');

test('trocar de workspace recria a seção: campos secretos e estado da empresa anterior não sobrevivem', () => {
  // key = id do workspace: o React descarta a seção (e o formulário com client_id/client_secret) a cada troca
  assert.match(settings, /<IntegracaoCbsSection key=\{currentCompany\?\.id\} \/>/);
});

test('segredos não vão para o armazenamento do navegador nem voltam do servidor para a tela', () => {
  assert.doesNotMatch(secao, /localStorage|sessionStorage|indexedDB/);
  // o client_secret é campo de senha sem preenchimento automático; nada da credencial é lido de volta
  assert.match(secao, /label="client_secret" type="password"[^\n]*autoComplete="new-password"/);
  assert.doesNotMatch(secao, /credencial\??\.(client_id|client_secret)/);
});

test('cadastro e ativação não pedem para redigitar CNPJ ou raiz: vêm do workspace e o servidor confere', () => {
  assert.doesNotMatch(secao, /Confirme a raiz/);
  assert.match(secao, /confirmation_cnpj_raiz: raiz/);
  assert.match(secao, /data-identificacao="workspace"/);
  assert.match(secao, /Salvar não testa a conexão nem consulta a Receita/);
  // remover explica que não revoga no portal
  assert.match(secao, /continua válida na Receita Federal: para revogá-la, use o portal oficial/);
});
