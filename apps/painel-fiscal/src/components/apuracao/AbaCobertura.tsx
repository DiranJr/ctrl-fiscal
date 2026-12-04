import React, { useState } from 'react';
import { Badge, Button, Table } from '@ctrl-fiscal/ui';
import { ApiCbs, ApiConsulta, NOME_ESTADO_COBERTURA, Solicitacao } from '@ctrl-fiscal/api-client';
import { ScreenSection, InfoTile } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, dataHora, mensagemErro, moduloDe } from './comum.js';
import { motivoNaoConsultar, tomCobertura } from './regras.js';

const NOME_API: Record<ApiConsulta, string> = {
  debitos: 'Débitos CBS', creditos: 'Créditos CBS', pagamentos: 'Pagamentos CBS (simulação)', recolhimentos: 'Recolhimentos CBS (simulação)',
};

/** Situação de cada API CBS: o que já foi carregado (inferido), lacunas, cota do dia e o botão de consulta. */
export const AbaCobertura: React.FC<AbaProps> = ({ api, companyId, ambiente, estado, config, perms, recarregarEstado, showToast }) => {
  const [enviando, setEnviando] = useState<ApiCbs | null>(null);
  const moduloCore = moduloDe(config, 'CBS', ambiente);

  const consultar = async (a: ApiCbs) => {
    setEnviando(a);
    try {
      await api.consultarCbs(companyId, a, ambiente, `apuracao-${companyId}-${a}-${Date.now()}`);
      showToast(`Consulta de ${NOME_API[a]} agendada. O worker envia, acompanha o tíquete e grava o arquivo.`, 'success');
      await recarregarEstado();
    } catch (err) {
      showToast(mensagemErro(err), 'error');
    } finally {
      setEnviando(null);
    }
  };

  return (
    <div className="pf-stack">
      <Notice variant="warning" title="Cobertura estimada, não apuração completa">{estado.cobertura.aviso}</Notice>
      <div className="pf-grid-2">
        {(['debitos', 'creditos'] as ApiCbs[]).map((a) => {
          const c = estado.cobertura.apis[a];
          const motivo = motivoNaoConsultar(moduloCore, perms, estado.cota.restantes[a]);
          return (
            <ScreenSection key={a} title={NOME_API[a]}
              description={<Badge status={tomCobertura(c.estado)} customLabel={NOME_ESTADO_COBERTURA[c.estado]} size="sm" />}
              actions={motivo ? undefined : (
                <Button size="sm" isLoading={enviando === a} disabled={!!enviando} onClick={() => consultar(a)}>Consultar agora</Button>
              )}>
              <div className="pf-grid-tiles">
                <InfoTile label="Carregado desde">{dataHora(c.desde)}</InfoTile>
                <InfoTile label="Carregado até">{dataHora(c.ate)}</InfoTile>
                <InfoTile label="Cota de hoje" hint="Limite publicado: 4 chamadas por dia, por API e por raiz.">
                  {estado.cota.usadas[a]} de {estado.cota.limite_por_api} usadas
                </InfoTile>
              </div>
              {c.carga_parcial && (
                <p style={{ fontSize: '0.8125rem', margin: '0.75rem 0 0' }}><Badge status="PARTIAL" customLabel="CARGA PARCIAL" size="sm" /> Os totais desta API não representam o período inteiro.</p>
              )}
              {c.lacunas.length > 0 && (
                <div style={{ marginTop: '0.75rem' }}>
                  <strong style={{ fontSize: '0.8125rem' }}>Lacunas (inferidas)</strong>
                  <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem', fontSize: '0.8125rem' }}>
                    {c.lacunas.map((l, i) => (
                      <li key={i}>{dataHora(l.de)} → {dataHora(l.ate)}: {l.texto}{l.previsao ? ' (previsão)' : ''}</li>
                    ))}
                  </ul>
                </div>
              )}
              {c.aguardando_carga.length > 0 && (
                <p style={{ fontSize: '0.8125rem', margin: '0.75rem 0 0' }}>{c.aguardando_carga.length} consulta(s) aguardando o arquivo do órgão.</p>
              )}
              {motivo && <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', margin: '0.75rem 0 0' }}>Consulta indisponível: {motivo}</p>}
            </ScreenSection>
          );
        })}
      </div>
      <ScreenSection title="Últimas sincronizações" description="Cada consulta: tíquete, situação e o motivo de qualquer erro. Nada é reenviado sem um novo pedido.">
        <Table<Solicitacao>
          caption="Últimas sincronizações da apuração"
          data={estado.ultimas_solicitacoes}
          keyExtractor={(s) => s.id}
          emptyMessage="Nenhuma consulta feita neste ambiente."
          columns={[
            { key: 'created_at', header: 'Pedida em', render: (s) => dataHora(s.created_at) },
            { key: 'api', header: 'API', render: (s) => NOME_API[s.api] },
            { key: 'origem', header: 'Origem', render: (s) => (s.origem === 'AUTOMATICA' ? 'Automática' : 'Manual') },
            { key: 'status', header: 'Situação', render: (s) => s.status_nome },
            { key: 'codigo', header: 'Motivo', render: (s) => (s.mensagem || s.codigo || '—') },
          ]}
        />
      </ScreenSection>
    </div>
  );
};
