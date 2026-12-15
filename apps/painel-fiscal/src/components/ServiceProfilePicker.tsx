import React, { useEffect, useState } from 'react';
import type { ServiceProfile } from '@ctrl-fiscal/api-client';
import { Badge, Button, Select } from '@ctrl-fiscal/ui';
import { useFiscal, logSafe } from '../context/FiscalContext.js';
import { Notice } from './screen/Notice.js';
import { planejarTroca, resultadoTroca, resumoTroca, type PlanoTroca, type ValoresServico } from './trocaPerfil.js';

const SITUACAO: Record<string, string> = { APPROVED: 'aprovado', PENDING_REVIEW: 'pendente de revisão', INACTIVE: 'inativo' };

/**
 * "Aplicar perfil de serviço": preenche os campos que o perfil define e vincula o perfil ao rascunho (o servidor
 * registra a versão). A escolha pode ser trocada a qualquer momento enquanto o rascunho é editável: os campos que
 * ainda são do perfil anterior passam a ser os do novo; os editados por quem prepara a nota só são substituídos com
 * decisão explícita (nada muda em silêncio). Perfis pendentes de revisão ajudam a preparar o rascunho, mas o
 * agendamento fica bloqueado até a aprovação.
 */
export const ServiceProfilePicker: React.FC<{
  /** Valores atuais dos campos de serviço do formulário (vazio = não preenchido). */
  valores: ValoresServico;
  /** Grupo IBS/CBS habilitado no formulário. */
  ibsHabilitado: boolean;
  /** Aplica a troca: valores finais dos campos do perfil e se o grupo IBS/CBS fica habilitado. */
  onApply: (p: ServiceProfile, valores: ValoresServico, ibsHabilitado: boolean) => void;
  onClear?: () => void;
  selectedId?: string | null;
  /** Motivo para não permitir a troca (ex.: rascunho na fila); o servidor também recusa. */
  bloqueio?: string | null;
}> = ({ valores, ibsHabilitado, onApply, onClear, selectedId = null, bloqueio = null }) => {
  const { clients, currentCompany } = useFiscal();
  const [profiles, setProfiles] = useState<ServiceProfile[] | null>(null);
  const [applied, setApplied] = useState<string>(selectedId || '');
  const [pendente, setPendente] = useState<{ perfil: ServiceProfile; plano: PlanoTroca } | null>(null);
  const [resumo, setResumo] = useState<{ titulo: string; linhas: string[] } | null>(null);

  useEffect(() => { setApplied(selectedId || ''); setPendente(null); }, [selectedId]);

  useEffect(() => {
    if (!currentCompany) return;
    let alive = true;
    clients.core.listServiceProfiles(currentCompany.id)
      .then((list) => { if (alive) setProfiles(list); })
      .catch((err) => { logSafe('perfis-servico', err); if (alive) setProfiles([]); });
    return () => { alive = false; };
  }, [clients.core, currentCompany]);

  if (profiles === null) return null;
  // Inativos não podem ser escolhidos, mas o vinculado continua visível (para trocar por outro ou desvincular).
  const opcoes = profiles.filter((p) => p.status !== 'INACTIVE' || p.id === applied);
  if (!opcoes.length) {
    return <p className="pf-muted">Nenhum perfil de serviço cadastrado (Configurações → Perfis de serviço).</p>;
  }
  const current = profiles.find((p) => p.id === applied);

  const concluir = (perfil: ServiceProfile, plano: PlanoTroca, substituirEditados: boolean) => {
    const anterior = current;
    onApply(perfil, resultadoTroca(valores, plano, substituirEditados), plano.ibsHabilitado);
    setApplied(perfil.id);
    setPendente(null);
    const linhas = resumoTroca(plano, substituirEditados);
    setResumo({
      titulo: anterior
        ? `Serviço trocado: “${anterior.name}” → “${perfil.name}”.`
        : `Perfil “${perfil.name}” aplicado.`,
      linhas: linhas.length ? linhas : ['Os campos já tinham os valores do perfil.'],
    });
  };

  const escolher = (id: string) => {
    setResumo(null);
    if (!id) {
      setApplied('');
      setPendente(null);
      onClear?.();
      setResumo({ titulo: 'Perfil desvinculado.', linhas: ['Os valores dos campos ficaram como estavam.'] });
      return;
    }
    const perfil = profiles.find((x) => x.id === id);
    if (!perfil || perfil.status === 'INACTIVE') return;
    const plano = planejarTroca(valores, current, perfil, ibsHabilitado);
    if (plano.conflitos.length) setPendente({ perfil, plano });
    else concluir(perfil, plano, false);
  };

  return (
    <div className="pf-form-stack">
      <div className="pf-form-grid">
        <Select label="Aplicar perfil de serviço" value={applied}
          disabled={!!bloqueio || !!pendente}
          onChange={(e) => escolher(e.target.value)}
          helperText={bloqueio || 'Opcional. Preenche os códigos e a tributação definidos no perfil; pode ser trocado depois.'}
          options={[{ value: '', label: applied ? 'Desvincular o perfil' : 'Selecione um perfil…' },
            ...opcoes.map((p) => ({ value: p.id, disabled: p.status === 'INACTIVE',
              label: `${p.name} (${p.national_code}) — ${SITUACAO[p.status] || p.status}` }))]} />
      </div>
      {pendente && (
        <Notice variant="warning" live>
          <div role="group" aria-label="Confirmar troca do perfil de serviço" data-no-dirty="">
            <strong>Trocar para “{pendente.perfil.name}”: há campos editados por você que o novo perfil também define.</strong>
            <ul className="pf-bullets">
              {pendente.plano.conflitos.map((c) => (
                <li key={c.campo}>{c.rotulo}: atual “{c.atual}” · perfil “{c.perfil}”</li>
              ))}
            </ul>
            {(pendente.plano.aplicar.length > 0 || pendente.plano.limpar.length > 0) && (
              <div className="pf-help">Os demais campos do serviço passam a ser os do novo perfil em qualquer opção.</div>
            )}
            <div className="pf-actions-row">
              <Button size="sm" variant="primary" onClick={() => concluir(pendente.perfil, pendente.plano, true)}>
                Usar os valores do perfil
              </Button>
              <Button size="sm" variant="secondary" onClick={() => concluir(pendente.perfil, pendente.plano, false)}>
                Manter meus valores
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setPendente(null)}>
                Cancelar a troca
              </Button>
            </div>
          </div>
        </Notice>
      )}
      {resumo && !pendente && (
        <Notice variant="info" live>
          <strong>{resumo.titulo}</strong>
          <ul className="pf-bullets">{resumo.linhas.map((l, i) => <li key={i}>{l}</li>)}</ul>
          <div>Tomador, valores, datas e retenções não foram alterados. A validação anterior deixa de valer: salve e
            valide de novo.</div>
        </Notice>
      )}
      {current && (
        <Notice variant={current.status === 'APPROVED' ? 'info' : 'warning'} live={!resumo}>
          <span style={{ display: 'inline-flex', gap: '0.375rem', alignItems: 'center', flexWrap: 'wrap' }}>
            Perfil “{current.name}” vinculado (versão {current.version})
            <Badge status={current.status === 'APPROVED' ? 'VALID' : 'PROCESSING'}
              customLabel={current.status === 'APPROVED' ? 'Aprovado' : current.status === 'INACTIVE' ? 'Inativo' : 'Pendente de revisão'} size="sm" />
          </span>
          {current.status === 'INACTIVE' && (
            <div>Perfil inativo: escolha outro perfil ou desvincule-o antes de agendar.</div>
          )}
          {current.status !== 'APPROVED' && current.status !== 'INACTIVE' && (
            <div>Pode preparar o rascunho, mas o agendamento só é liberado depois da aprovação do perfil em
              Configurações → Perfis de serviço.</div>
          )}
          <div>Os valores aplicados continuam editáveis.</div>
        </Notice>
      )}
    </div>
  );
};
