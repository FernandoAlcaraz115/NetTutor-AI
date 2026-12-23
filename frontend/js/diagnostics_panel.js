/**
 * Panel de Diagnóstico Técnico de NetTutorIA (Enterprise SaaS Style)
 */
export class DiagnosticsPanel {
  constructor(containerElement, onAskTutorAboutFinding) {
    this.container = containerElement;
    this.onAskTutor = onAskTutorAboutFinding;
    this.revealed = new Map(); // finding.id -> nivel de pista ya revelado (0 a 3)
  }

  // Al cambiar de práctica se vuelven a ocultar todas las pistas
  reset() {
    this.revealed.clear();
  }

  render(report) {
    this.container.innerHTML = '';

    if (!report || !report.findings || report.findings.length === 0) {
      this.container.innerHTML = `
        <div class="diag-kpi-bar">
          <div class="diag-kpi-card errors">
            <span class="diag-kpi-value">0</span>
            <span class="diag-kpi-label">Errores</span>
          </div>
          <div class="diag-kpi-card warnings">
            <span class="diag-kpi-value">0</span>
            <span class="diag-kpi-label">Advertencias</span>
          </div>
          <div class="diag-kpi-card score">
            <span class="diag-kpi-value">100%</span>
            <span class="diag-kpi-label">Consistencia</span>
          </div>
        </div>
        <div class="empty-diagnostics-box">
          <div class="empty-icon">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="20 6 9 17 4 12"></polyline>
            </svg>
          </div>
          <div class="empty-title">Red 100% Consistente</div>
          <p class="empty-subtitle">No se detectaron inconsistencias en enlaces, subredes o modos de puerto en esta práctica.</p>
        </div>
      `;
      return;
    }

    // Barra de KPIs superior
    const kpiBar = document.createElement('div');
    kpiBar.className = 'diag-kpi-bar';
    kpiBar.innerHTML = `
      <div class="diag-kpi-card errors">
        <span class="diag-kpi-value">${report.errors_count}</span>
        <span class="diag-kpi-label">Errores</span>
      </div>
      <div class="diag-kpi-card warnings">
        <span class="diag-kpi-value">${report.warnings_count}</span>
        <span class="diag-kpi-label">Advertencias</span>
      </div>
      <div class="diag-kpi-card score">
        <span class="diag-kpi-value">${report.score_percentage}%</span>
        <span class="diag-kpi-label">Consistencia</span>
      </div>
    `;
    this.container.appendChild(kpiBar);

    // Lista de tarjetas de hallazgos
    report.findings.forEach(finding => {
      const card = document.createElement('div');
      card.className = `finding-card ${finding.severity}`;
      this.renderCard(card, finding);
      this.container.appendChild(card);
    });
  }

  // La tarjeta solo muestra lo que el estudiante ya pidió: pista, dónde mirar y solución
  renderCard(card, finding) {
    const level = this.revealed.get(finding.id) || 0;
    const layer = (finding.layer || '').replace(/^L/, '');
    const location = level >= 2 && finding.interface_name
      ? `${finding.device_name} : ${finding.interface_name}`
      : finding.device_name;
    const title = level >= 3 ? finding.title : `Problema de Capa ${layer} en ${finding.device_name}`;

    const step = (label, text) => `
      <div class="finding-step">
        <span class="finding-step-label">${label}</span>
        <div class="finding-desc">${this.escapeHtml(text)}</div>
      </div>`;

    card.innerHTML = `
      <div class="finding-header">
        <div class="finding-badges">
          <span class="finding-pill ${finding.severity}">[${this.escapeHtml(finding.layer)}] ${this.escapeHtml(finding.severity.toUpperCase())}</span>
          <span class="finding-device-tag">${this.escapeHtml(location)}</span>
        </div>
      </div>
      <div class="finding-title">${this.escapeHtml(title)}</div>
      ${level >= 1 ? step('Pista 1 · Concepto', finding.hint_level1) : ''}
      ${level >= 2 ? step('Pista 2 · Dónde mirar', finding.hint_level2) : ''}
      ${level >= 3 ? step('Causa', finding.description) : ''}
      ${level >= 3 ? `
        <div class="finding-step">
          <span class="finding-step-label">Solución</span>
          <pre class="finding-solution">${this.escapeHtml(finding.technical_solution)}</pre>
        </div>` : ''}
      <div class="finding-actions">
        ${level < 3 ? `<button class="finding-ask-btn finding-reveal-btn" type="button">${['Ver pista 1', 'Ver pista 2', 'Ver solución'][level]}</button>` : ''}
        <button class="finding-ask-btn finding-tutor-btn" type="button">Preguntar al tutor</button>
      </div>
    `;

    const revealBtn = card.querySelector('.finding-reveal-btn');
    if (revealBtn) {
      revealBtn.addEventListener('click', () => {
        this.revealed.set(finding.id, level + 1);
        this.renderCard(card, finding);
        (card.querySelector('.finding-reveal-btn') || card.querySelector('.finding-tutor-btn')).focus();
      });
    }
    card.querySelector('.finding-tutor-btn').addEventListener('click', () => {
      if (this.onAskTutor) this.onAskTutor(finding, Math.max(level, 1));
    });
  }

  escapeHtml(str) {
    if (!str) return '';
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  }
}
