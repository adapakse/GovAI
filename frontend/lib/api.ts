import {
  ACTING_EXPIRED_URL, clearSession, ensureFreshToken, errorDetail, exitTenantSession, isActingAsTenant,
} from './auth';
import { getActiveLocale } from './locale';

// Adresy mogą być względne (/api, /gateway) — wtedy aplikacja działa pod każdą
// subdomeną organizacji ({slug}.govai.pl) z jednego obrazu, bez CORS.
const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
const WS  = process.env.NEXT_PUBLIC_WS_URL  ?? 'ws://localhost:8000';

/** Pełny adres WebSocket: względny NEXT_PUBLIC_WS_URL (np. "/api") liczony z adresu strony. */
export function wsUrl(path: string): string {
  if (WS.startsWith('/') && typeof window !== 'undefined') {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}${WS}${path}`;
  }
  return `${WS}${path}`;
}

export async function authHeaders(): Promise<Record<string, string>> {
  const token = await ensureFreshToken();
  // Accept-Language: API i gateway zwracają komunikaty (błędy, raporty, etykiety
  // z katalogów w bazie) w języku aktywnym w UI.
  const base = { 'Content-Type': 'application/json', 'Accept-Language': getActiveLocale() };
  if (!token) return base;
  return { ...base, 'Authorization': `Bearer ${token}` };
}

export function handle401() {
  // Wygasł token wejścia do organizacji — wracamy do sesji super-admina zamiast wylogowania
  if (isActingAsTenant() && exitTenantSession()) {
    if (typeof window !== 'undefined') window.location.href = ACTING_EXPIRED_URL;
    return;
  }
  clearSession();
  if (typeof window !== 'undefined') window.location.href = '/login';
}

// Hasło tymczasowe: API odrzuca wszystko poza zmianą hasła (403 + X-GovAI-Error).
export function isPasswordChangeRequired(r: Response): boolean {
  return r.status === 403 && r.headers.get('X-GovAI-Error') === 'password_change_required';
}

// Konto musi mieć MFA, a go nie skonfigurowało (048): API przepuszcza tylko konfigurację MFA
export function isMfaSetupRequired(r: Response): boolean {
  return r.status === 403 && r.headers.get('X-GovAI-Error') === 'mfa_setup_required';
}

export function handleMfaSetupRequired() {
  if (typeof window !== 'undefined' && window.location.pathname !== '/security') {
    window.location.href = '/security';
  }
}

export function handlePasswordChangeRequired() {
  if (typeof window !== 'undefined' && window.location.pathname !== '/change-password') {
    window.location.href = '/change-password';
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(`${API}${path}`, {
    method,
    cache: 'no-store',
    headers: await authHeaders(),
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) { handle401(); throw new Error('HTTP 401'); }
  if (isPasswordChangeRequired(r)) { handlePasswordChangeRequired(); }
  if (isMfaSetupRequired(r)) { handleMfaSetupRequired(); }
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    throw new Error(errorDetail(err) ?? `${method} ${path} → ${r.status}`);
  }
  return r.json();
}

const get   = <T>(path: string) => request<T>('GET', path);
const post  = <T>(path: string, body?: unknown) => request<T>('POST', path, body);
const patch = <T>(path: string, body: unknown) => request<T>('PATCH', path, body);
const put   = <T>(path: string, body: unknown) => request<T>('PUT', path, body);
const del   = <T>(path: string) => request<T>('DELETE', path);

// ── Typy ────────────────────────────────────────────────────────────────────

export type RiskLevel = 'minimal' | 'limited' | 'high' | 'unacceptable';
export type AgentStatus = 'active' | 'suspended' | 'quarantined' | 'retired';
export type ClassificationConfidence = 'high' | 'medium' | 'low';
export type PolicyResult = 'allowed' | 'blocked' | 'oversight_required' | 'error';
export type OversightStatus = 'pending' | 'approved' | 'rejected' | 'escalated';

export type DeclStatus = 'yes' | 'no' | 'partial' | 'na' | '';

export interface ComplianceDecl {
  [key: string]: { status: DeclStatus; notes: string };
}

export interface Agent {
  id: string;
  name: string;
  description: string;
  owner_name: string;
  owner_email: string;
  team: string;
  risk_level: RiskLevel;
  annex_iii_cat: string | null;
  legal_basis: string | null;
  // Pewność automatycznej klasyfikacji (migracja 035): low = do weryfikacji przez człowieka
  classification_confidence?: ClassificationConfidence | null;
  classification_note?: string | null;
  status: AgentStatus;
  requires_oversight: boolean;
  model_id: string;
  monthly_budget_eur: number;
  allowed_data_cats: string[];
  // Bramka: modele do wyboru polem "model" (model_id zawsze dozwolony) i obsługa PII
  allowed_models?: string[];
  pii_mode?: PiiMode;
  pii_profile?: PiiProfile | null;
  // Reguły funkcji (atrybucja bez nagłówków, E8.2) i wybór agenta docelowego (E8.7)
  feature_rules?: FeatureRule[] | null;
  created_at: string;
  updated_at: string;
  // v3 registry fields
  version: string | null;
  last_reviewed_at: string | null;
  next_review_date: string | null;
  compliance_decl: ComplianceDecl | null;
  processes_personal_data: boolean;
  gdpr_legal_basis: string | null;
  data_retention_days: number | null;
  intended_purpose: string | null;
  intended_users: string | null;
  geographic_scope: string | null;
  input_modalities: string[];
  output_modalities: string[];
  integration_points: string[];
  model_version: string | null;
  technical_contact_email: string | null;
  compliance_officer_email: string | null;
  cost_alert_threshold_eur: number | null;
  // odporność (045): przełączenie na kolejnego dostawcę przy awarii
  failover_allowed?: boolean;
}

export interface OversightTask {
  id: string;
  agent_id: string;
  agent_name: string;
  risk_level: RiskLevel;
  task_id: string;
  decision_type: string;
  agent_decision: string;
  confidence: number | null;
  status: OversightStatus;
  ttl_expires_at: string;
  created_at: string;
  // Sprawa z Local Gateway: treść leży w bramce (content_url) — panel pokazuje „Pokaż treść” (E4.1)
  gateway_id?: string | null;
  gateway_content_url?: string | null;
}

// Local Gateway — bramki organizacji (rejestr, stan z heartbeat, polecenia, pakiet konfiguracji)
export type GatewayStatus = 'pending' | 'active' | 'revoked';
export type GatewayCommandName = 'reload' | 'restart' | 'flush' | 'set_log_level' | 'diagnostics';
export interface Gateway {
  id: string;
  name: string;
  environment: string;
  status: GatewayStatus;
  deployment_kind: string | null;
  gateway_version: string | null;
  bundle_version: number | null;
  outbox_pending: number | null;
  last_event_seq?: number | null;
  event_gaps?: number;
  content_url?: string | null;   // adres strony podglądu treści w sieci klienta (nadzór wariant A)
  last_seen_at: string | null;
  enrolled_at: string | null;
  revoked_at: string | null;
  created_at: string;
}
export interface GatewayCommand {
  id: string;
  command: GatewayCommandName;
  params: Record<string, string>;
  status: 'pending' | 'delivered' | 'acked' | 'failed' | 'expired';
  result: Record<string, unknown> | null;
  created_at: string;
  delivered_at: string | null;
  acked_at: string | null;
  expires_at: string;
}
export interface SignedBundle {
  payload: { schema: number; tenant: { slug: string }; agents: unknown[]; policies: unknown[]; api_keys: unknown[]; providers: unknown[]; max_stale_days: number };
  digest: string;
  signature: string;
  key_id: string;
  issued_at: string;
}

export type PiiMode = 'mask' | 'audit' | 'block';

// Reguła funkcji agenta (docs/gateway-api.md §6a): dopasowanie komunikatu systemowego albo nazwy schematu
// odpowiedzi → etykieta funkcji w audycie, opcjonalnie agent docelowy tej samej organizacji.
export type FeatureRuleSource = 'system' | 'schema_name';
export type FeatureRuleMatch = 'prefix' | 'contains' | 'regex';
export interface FeatureRule {
  source: FeatureRuleSource;
  match: FeatureRuleMatch;
  pattern: string;
  feature: string;
  agent_id?: string;
}

export interface AgentTransferResult {
  source_agent_id: string;
  target_agent_id: string;
  api_keys_moved: number;
  rule_references_rewritten: number;
  feature_rules_copied: number;
}

// Profil PII agenta (kategoria × źródło → akcja); null = profil z pii_mode
export type PiiAction = 'allow' | 'audit' | 'pseudonymize' | 'mask' | 'block';
export interface PiiProfile {
  template?: string;
  default: PiiAction;
  by_category: Record<string, PiiAction>;
  by_source?: Record<string, Record<string, PiiAction>>;
  allowlist?: string[];
  shadow?: boolean;
}
export interface PiiProfileTemplates {
  templates: Record<string, PiiProfile>;
  categories: string[];
  sources: string[];
  actions: PiiAction[];
}

// Atrybucja wywołania bramki (audit_log.metadata.attribution)
export interface AuditAttribution {
  feature?: string;
  end_user?: string;
  client?: string;
  user?: string;
  api_key_id?: string;
  auth_via?: string;
  user_id?: string;
}

export interface AuditEntry {
  time: string;
  id: string;
  agent_id: string;
  agent_name: string;
  task_id: string;
  call_id: string;
  event_type: string;
  policy_result: PolicyResult;
  pii_categories: string[];
  pii_count: number;
  // PII bieżącej wiadomości (bez historii rozmowy) — wpisy od 2026-12-08; brak = znana tylko liczba z całego żądania
  pii_new_count?: number;
  pii_new_categories?: string[];
  latency_ms: number | null;
  cost_eur: number | null;
  block_reason: string | null;
  input_hash: string | null;
  attribution?: AuditAttribution;
  has_images?: boolean;
  pii_mode?: PiiMode;
}

export interface DashboardSummary {
  period_days: number;
  agents: { total: number; active: number; suspended: number; high_risk: number };
  calls: {
    total_calls: number; blocked: number; oversight_required: number; errors: number;
    pii_calls: number; total_cost_eur: number; avg_latency_ms: number | null;
  };
  pending_oversight: number;
  top_agents: { agent_name: string; calls: number; blocked: number; cost_eur: number }[];
  recent_alerts: { time: string; agent_name: string; event_type: string; policy_result: string; block_reason: string | null }[];
}

export interface Policy {
  id: string;
  name: string;
  policy_code: string | null;
  level: 'org' | 'team' | 'agent';
  rule_type: 'allow' | 'deny' | 'require_oversight';
  condition_json: { keywords?: string[]; [key: string]: unknown };
  action_json: { reason?: string; [key: string]: unknown };
  priority: number;
  active: boolean;
  version: number;
  created_by: string | null;
  created_at: string;
}

export interface AiActRequirement {
  id: string;
  risk_level: RiskLevel;
  article_ref: string;
  requirement_title: string;
  requirement_text: string;
  active: boolean;
  sort_order: number;
  default_severity: 'critical' | 'major' | 'minor';
  default_deadline_days: number;
  decl_key: string | null;
  created_at: string;
  // true = wiersz katalogu platformy (zarządza GovAI) — zmiana tylko przez super-admina
  is_platform?: boolean;
  // katalog wersjonowany (040)
  jurisdiction?: string; requirement_key?: string | null; release_id?: string | null; release_version?: string | null;
  effective_from?: string | null; effective_to?: string | null; upcoming?: boolean; change_kind?: ChangeKind | null;
  addressee?: Addressee; informative?: boolean; quote?: string | null; applies_when?: Record<string, unknown>;
}
export type ChangeKind = 'unchanged' | 'new' | 'changed' | 'relaxed' | 'withdrawn' | 'date_shift' | 'editorial';
export type Addressee = 'provider' | 'deployer' | 'both';
export type ReleaseStatus = 'draft' | 'in_review' | 'published' | 'superseded';
export interface CatalogRelease {
  id: string; jurisdiction: string; version: string; status: ReleaseStatus; title: string; notes: string | null; source_ids: string[];
  prepared_by: string | null; reviewed_by: string | null; published_at: string | null; effective_from: string | null;
  created_at: string; updated_at: string; items_count: number;
}
export interface CatalogItem {
  id: string; release_id: string; risk_level: RiskLevel; article_ref: string; requirement_title: string; requirement_text: string;
  active: boolean; sort_order: number; default_severity: 'critical' | 'major' | 'minor'; default_deadline_days: number; decl_key: string | null;
  source_id: string | null; jurisdiction: string; requirement_key: string | null; applies_when: Record<string, unknown>;
  effective_from: string | null; effective_to: string | null; change_kind: ChangeKind | null; supersedes_id: string | null;
  supersedes_article_ref: string | null; supersedes_title: string | null; refines_requirement_id: string | null; relation_kind: string | null;
  addressee: Addressee; informative: boolean; quote: string | null; created_at: string;
}
export interface CatalogItemBody {
  risk_level: RiskLevel; article_ref: string; requirement_title: string; requirement_text: string; requirement_key?: string;
  change_kind: ChangeKind; supersedes_key?: string; supersedes_id?: string; effective_from?: string; effective_to?: string;
  addressee: Addressee; informative: boolean; quote?: string; default_severity: 'critical' | 'major' | 'minor'; default_deadline_days: number;
  decl_key?: string; applies_when?: Record<string, unknown>; source_id?: string;
}
export interface LegalSource {
  id: string; key: string; jurisdiction: string; kind: string; identifier: string | null; title: string; publisher: string | null; url: string;
  fetch_method: string; fetch_notes: string | null; version_date: string | null; in_force_from: string | null; authoritative: boolean;
  notes: string | null; created_at: string; updated_at: string; documents_count: number;
}
export interface LegalDocument {
  id: string; source_id: string; file_name: string; mime_type: string; size_bytes: number; sha256: string; storage: string;
  version_date: string | null; note: string | null; created_at: string; uploaded_by_name: string | null;
}

export type DataSensitivityLevel = 'public' | 'internal' | 'confidential' | 'privileged';
export type ProviderType = 'openai' | 'anthropic' | 'deepseek' | 'google' | 'bielik' | 'ollama' | 'vllm' | 'custom' | 'azure';

export interface Provider {
  id: string;
  name: string;
  provider_type: ProviderType;
  model_ids: string[];
  base_url: string | null;
  api_key_env: string | null;
  // Azure OpenAI: api-version (null = domyślna bramki)
  api_version?: string | null;
  max_data_sensitivity: DataSensitivityLevel;
  active: boolean;
  priority: number;
  is_healthy: boolean;
  last_health_check_at: string | null;
  // zdrowie dostawców (045): sonda / ocena z ruchu, histereza
  health_probe_enabled?: boolean;
  health_probe_interval_s?: number;
  auto_health?: boolean;
  consecutive_failures?: number;
  last_probe_at?: string | null;
  last_probe_latency_ms?: number | null;
  last_probe_error?: string | null;
  notes: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  // true = provider platformy (zarządza GovAI) — zmiana tylko przez super-admina
  is_platform?: boolean;
  // Własny klucz API organizacji ustawiony (sam klucz nigdy nie wraca z API)
  has_api_key?: boolean;
}

export type RequirementDeclStatus = 'yes' | 'no' | 'partial' | 'na' | 'undeclared';

export interface RequirementAssessment {
  article: string;
  title: string;
  description: string;
  status: RequirementDeclStatus;
  severity: 'critical' | 'major' | 'minor';
  deadline_days: number;
  source: 'auto' | 'declared' | 'undeclared';
  notes: string;
}

export interface ComplianceReport {
  agent_id: string;
  agent_name: string;
  risk_level: RiskLevel;
  status: 'compliant' | 'gaps_found' | 'critical';
  gaps_count: number;
  requirements: RequirementAssessment[];
  summary: string;
}

// ── API calls ────────────────────────────────────────────────────────────────

// ── Wykorzystanie i budżety (/usage) ──────────────────────────────────────────
export type BudgetEnforcement = 'off' | 'alert' | 'block';
export type BudgetState = 'no_budget' | 'ok' | 'at_risk' | 'threshold' | 'exceeded' | 'blocked';

// System AI (migracja 032): jedno zastosowanie AI w procesie biznesowym; agenci w bramce są komponentami
export type Coverage = 'unmanaged' | 'known' | 'monitored' | 'controlled';
export type AiActRole = 'provider' | 'deployer' | 'both';
export type HighRiskBasis = 'annex_i' | 'annex_iii' | 'none';
export type Autonomy = 'assist' | 'recommend' | 'act';
export interface AiSystemPassport {
  name: string; description: string | null; business_process: string | null;
  owner_name: string | null; owner_email: string | null; owner_user_id: string | null; org_unit_id: string | null;
  jurisdictions: string[]; ai_act_role: AiActRole | null; high_risk_basis: HighRiskBasis | null;
  interacts_with_persons: boolean | null; generates_content: boolean | null; autonomy: Autonomy | null;
  placed_on_market_at: string | null; status: 'active' | 'retired';
}
export interface AiSystem extends AiSystemPassport {
  id: string; passport_version: number; created_at: string; updated_at: string;
  agents_total: number; agents_active: number; risk_level: RiskLevel | null; requires_oversight: boolean;
  coverage: Coverage; effective_jurisdictions: string[]; tenant_jurisdictions: string[];
  lifecycle_stage: LifecycleStage; lifecycle_note: string | null;
}
export interface AiSystemComponent {
  id: string; name: string; status: AgentStatus; risk_level: RiskLevel; requires_oversight: boolean;
  model_id: string; pii_mode: string | null; has_pii_profile: boolean; monthly_budget_eur: number;
}
export interface AiSystemVersion {
  version: number; changed_fields: string[]; changed_by: string | null; changed_by_name: string | null;
  note: string | null; created_at: string; snapshot: Record<string, unknown>;
}
export interface AiSystemDetail extends AiSystem { agents: AiSystemComponent[]; versions: AiSystemVersion[] }

// Cykl życia z akceptacjami (migracja 034)
export type LifecycleStage = 'proposed' | 'assessment' | 'pilot' | 'production' | 'rejected' | 'retired';
export type LifecycleTarget = 'pilot' | 'production';
export type GateDecision = 'approve' | 'reject' | 'return' | 'reservation';
export interface ApprovalGate {
  gate: string; permission: string; min_approvals: number; approvals: number;
  status: 'pending' | 'approved' | 'rejected' | 'returned'; approved_by: string[];
}
export interface ApprovalDecision {
  id: number; gate: string; user_id: string | null; user_email: string | null; user_name: string | null;
  decision: GateDecision; comment: string | null; created_at: string;
}
export interface ApprovalRequest {
  id: string; system_id: string; target_stage: LifecycleTarget;
  status: 'pending' | 'approved' | 'rejected' | 'returned' | 'cancelled';
  requested_by: string | null; requested_by_name?: string | null; passport_version: number; risk_level: RiskLevel;
  gates: ApprovalGate[]; note: string | null; created_at: string; decided_at: string | null;
  decisions?: ApprovalDecision[]; can_decide_gates?: string[]; self_approval_conflict?: boolean;
}
export interface LifecycleSettings { lifecycle_enforced: boolean; allow_self_approval: boolean }
export interface SystemLifecycle {
  stage: LifecycleStage; note: string | null; risk_level: RiskLevel; settings: LifecycleSettings;
  can_request: Record<LifecycleTarget, boolean>;
  templates: Record<LifecycleTarget, { gates: Omit<ApprovalGate, 'approvals' | 'status' | 'approved_by'>[]; blocked: boolean } | null>;
  current: ApprovalRequest | null; history: ApprovalRequest[];
}
export interface PendingApproval extends ApprovalRequest { system_name: string; owner_user_id: string | null; can_decide_gates: string[] }

// Widoki ról (krok 1g)
export type WorkspaceKind = 'cro' | 'compliance' | 'cto' | 'ceo' | 'board';
export interface WorkspaceApproval { id: string; system_id: string; system_name: string; target_stage: LifecycleTarget; risk_level: RiskLevel; created_at: string; pending_gates: string[] | null }
export interface WorkspaceRisks { open: number; high: number; accepted: number; review_overdue: number; max_score: number; heatmap?: { likelihood: number; impact: number; n: number }[]; items?: (Risk & { owner_name: string | null })[] }
export interface WorkspaceActions { open: number; overdue: number; critical_open: number; done_30d: number; items?: RemediationAction[] }
export interface WorkspaceObligations { declared: number; validated: number; awaiting_validation: number; rejected: number; declared_gaps: number; systems?: { system_id: string; name: string; risk_level: RiskLevel; lifecycle_stage: LifecycleStage; required: number; declared: number; validated: number; declared_gaps: number }[] }
export interface WorkspaceEvidenceItem { id: string; title: string; valid_until: string | null; system_id: string; system_name: string; review_status: string }
export interface WorkspaceEvidence { current: number; awaiting_review: number; expired: number; expiring: number; expiring_items?: WorkspaceEvidenceItem[] }
export interface WorkspaceGateway { calls: { total: number; blocked: number; budget_blocked: number; lifecycle_blocked: number; errors: number; cost_eur: number; pii_detected: number; days: number }; gateways?: { id: string; name: string; status: string; gateway_version: string | null; last_seen_at: string | null; outbox_pending: number | null; stale: boolean }[]; agents?: { active: number; suspended: number; quarantined: number; budget_block: number }; oversight_pending: number }
export interface Workspace {
  governance?: Governance;
  value?: ValueWorkspace;
  kind: WorkspaceKind;
  systems: { total: number; by_stage: Record<string, number>; by_risk: Record<string, number> };
  approvals?: WorkspaceApproval[]; approvals_pending?: number;
  risks?: WorkspaceRisks; actions?: WorkspaceActions; obligations?: WorkspaceObligations;
  evidence?: WorkspaceEvidence;
  gateway?: WorkspaceGateway;
  decisions?: { id: string; system_id: string; system_name: string; target_stage: LifecycleTarget; status: 'approved' | 'rejected'; decided_at: string | null; risk_level: RiskLevel }[];
  reviews_overdue?: { id: string; name: string; risk_level: RiskLevel; next_review_date: string; system_id: string | null }[];
  incidents?: WorkspaceIncidents; kris?: WorkspaceKris;
  regulatory?: RegulatoryOverview;
  discovery?: DiscoverySummary;
  integrations?: { webhooks_total: number; webhooks_disabled: number; pending: number; failed_24h: number; delivered_24h: number; sentinel_enabled: boolean; sentinel_error: boolean };
  access?: { keys_overdue_rotation: number; shared_keys: number; keys_unused: number; keys_without_owner: number; requests_pending: number; other_credentials: number };
}
// Migawki pakietów (039): zamrożony stan widoku roli z datą, różnica do poprzedniej, PDF
export interface SnapshotDiffEntry { previous: number; current: number; delta: number }
export interface Snapshot {
  id: string; kind: WorkspaceKind; title: string; period_days: number;
  kpis: Record<string, number>; diff: Record<string, SnapshotDiffEntry> | null; previous_id: string | null;
  created_at: string; created_by_name: string | null; payload?: Workspace;
}
export interface BankDemoSeeded { accounts: { email: string; full_name: string; role: string; password: string }[]; system_ids: Record<string, string>; systems: number; agents: number; users: number }


// Ocena i dowody (migracja 037): obowiązki w trzech kolumnach, biblioteka dowodów, działania naprawcze, rejestr ryzyk
export type DeclaredStatus = 'yes' | 'partial' | 'no' | 'na';
export type ValidationStatus = 'pending' | 'validated' | 'rejected';
export type EvidenceKind = 'document' | 'test_result' | 'policy' | 'certificate' | 'assessment' | 'other';
export type ActionStatus = 'open' | 'in_progress' | 'done' | 'cancelled';
export type Severity = 'critical' | 'major' | 'minor';
export type RiskCategory = 'legal' | 'operational' | 'model' | 'data' | 'security' | 'ethical' | 'financial';
export type RiskTreatment = 'accept' | 'mitigate' | 'transfer' | 'avoid';
export type RiskStatus = 'open' | 'mitigating' | 'accepted' | 'closed';
export interface Obligation {
  requirement_id: string; obligation_id?: string | null; article_ref: string; title: string; text: string; severity: Severity; deadline_days: number;
  decl_key: string | null; is_platform: boolean;
  declared_status: DeclaredStatus | null; declared_note: string | null; declared_by_name: string | null; declared_by?: string | null;
  declared_at: string | null; declared_source: 'system' | 'agent' | null;
  validation_status: ValidationStatus; validation_note: string | null; validated_by_name: string | null; validated_at: string | null;
  evidence_count: number; evidence_accepted: number; open_actions: number;
  jurisdiction?: string; release_version?: string | null; change_kind?: ChangeKind | null; addressee?: Addressee; informative?: boolean;
  upcoming?: boolean; effective_from?: string | null; needs_revalidation?: boolean;
  org_profile_unknown?: boolean;   // 055: może dotyczyć — typ/wielkość organizacji nieustalone
}
export interface ObligationsSummary {
  total: number; declared: number; validated: number; rejected: number; gaps: number; with_evidence: number;
  evidence_current: number; actions_open: number; actions_overdue: number; risks_open: number; risk_max_score: number | null;
  upcoming?: number; needs_revalidation?: number; informative?: number;
}
export interface Obligations { system_id: string; risk_level: RiskLevel; summary: ObligationsSummary; items: Obligation[] }
export interface Evidence {
  id: string; system_id: string; title: string; kind: EvidenceKind; description: string | null; file_name: string; mime_type: string;
  size_bytes: number; sha256: string; storage: string; version: number; supersedes_id: string | null;
  status: 'current' | 'superseded' | 'withdrawn'; valid_until: string | null;
  review_status: 'pending' | 'accepted' | 'rejected'; review_note: string | null; reviewed_at: string | null;
  created_at: string; uploaded_by: string | null; uploaded_by_name: string | null; reviewed_by_name: string | null; requirement_ids: string[];
}
// Zmiany przepisów i powiadomienia (041)
export type DeltaKind = 'new_gap' | 'changed_revalidate' | 'relaxed' | 'withdrawn' | 'date_shift' | 'classification_review';
export type RolloutStatus = 'pending' | 'announced' | 'applied' | 'failed';
export interface ComplianceDelta {
  id: string; system_id: string; system_name: string; from_release_id: string | null; to_release_id: string;
  jurisdiction: string; release_version: string; release_title: string; published_at: string | null;
  kind: DeltaKind; requirement_id: string | null; requirement_key: string | null; article_ref: string | null; title: string;
  severity: Severity; effective_from: string | null; action_id: string | null; action_status: ActionStatus | null;
  action_due_date: string | null; created_at: string;
}
export interface ComplianceChangeRelease {
  id: string; jurisdiction: string; version: string; title: string; published_at: string | null; effective_from: string | null;
  rollout_status: RolloutStatus; announced_at: string | null; applied_at: string | null; deltas: number; systems: number;
}
export interface ComplianceSnapshot {
  id: string; release_id: string | null; release_version: string | null; jurisdiction: string;
  overall: 'compliant' | 'gaps' | 'upcoming_gaps' | 'unknown'; gaps: number; upcoming_gaps: number; computed_at: string;
}
// Incydenty i KRI (044)
export type IncidentSeverity = 'critical' | 'major' | 'minor';
export type IncidentKind = 'security' | 'pii' | 'availability' | 'compliance' | 'model_behaviour' | 'cost' | 'other';
export type IncidentStatus = 'open' | 'investigating' | 'contained' | 'closed' | 'rejected';
export interface IncidentEvent { id: string; kind: string; from_status: string | null; to_status: string | null; note: string | null; payload: Record<string, unknown>; user_id: string | null; user_name: string | null; created_at: string }
export interface IncidentAction { id: string; title: string; severity: Severity; status: ActionStatus; due_date: string | null; system_id: string; system_name: string; owner_name: string | null }
export interface Incident {
  id: string; seq: number; number: string; title: string; description: string | null; severity: IncidentSeverity; kind: IncidentKind; status: IncidentStatus;
  system_id: string | null; system_name: string | null; agent_id: string | null; agent_name: string | null; agent_status: string | null;
  source: 'manual' | 'kri_breach' | 'oversight' | 'gateway_event'; source_ref: string | null; impact: string | null; affected_count: number | null;
  root_cause: string | null; detected_at: string; contained_at: string | null; closed_at: string | null; owner_user_id: string | null; owner_name: string | null;
  escalated_to: 'cro' | 'ceo' | null; escalated_at: string | null; closure_note: string | null; closure_evidence_id: string | null; closure_evidence_title: string | null;
  contained_agent_id: string | null; created_by: string | null; created_by_name: string | null; created_at: string; updated_at: string;
  actions_total: number; actions_open: number; events?: IncidentEvent[]; actions?: IncidentAction[];
}
export type KriCode = 'blocked_ratio' | 'pii_detections' | 'cost_eur' | 'error_ratio' | 'oversight_pending_age_h' | 'actions_overdue' | 'evidence_expired' | 'high_risk_without_validation' | 'providers_without_failover' | 'commitments_overdue' | 'tools_unreviewed_write_execute';
export type KriStatus = 'ok' | 'warn' | 'critical';
export interface Kri {
  id: string; code: KriCode; name: string; category: 'technical' | 'compliance' | 'risk'; scope: 'tenant' | 'system' | 'agent'; scope_id: string | null; scope_name: string | null;
  time_window: '1h' | '24h' | '7d' | '30d'; direction: 'above' | 'below'; warn_threshold: number | null; critical_threshold: number | null;
  anomaly_factor: number; anomaly_windows: number; anomaly_enabled: boolean; auto_incident: boolean; enabled: boolean; is_default: boolean;
  owner_user_id: string | null; owner_name: string | null; last_value: number | null; last_status: KriStatus | null; last_computed_at: string | null;
  open_breaches: number; unit: string; trend?: { computed_at: string; value: number; status: KriStatus }[]; breaches_30d?: number;
}
export interface KriBreach {
  id: string; kri_id: string; code: KriCode; kri_name: string; category: string; scope: string; scope_id: string | null; kind: 'threshold' | 'anomaly';
  level: 'warn' | 'critical'; status: 'open' | 'acknowledged' | 'resolved'; started_at: string; ended_at: string | null; peak_value: number;
  threshold: number | null; baseline: number | null; acknowledged_at: string | null; note: string | null; incident_id: string | null; incident_seq: number | null; unit: string;
}
export interface WorkspaceIncidents { open: number; open_critical: number; open_major: number; critical_unowned: number; closed_period: number; material_period: number; avg_close_days: number; escalated_open: number; days: number; items?: { id: string; seq: number; title: string; severity: IncidentSeverity; kind: IncidentKind; status: IncidentStatus; detected_at: string; system_id: string | null; system_name: string | null; owner_name: string | null; escalated_to: string | null }[] }
export interface WorkspaceKris { enabled: number; critical: number; warn: number; breaches_open: number; breaches_30d: number; items?: Kri[] }
// Symulator polityk, zdrowie dostawców, oś czasu (045, etap 2b)
export type SimulationOutcome = 'allowed' | 'blocked' | 'oversight_required' | 'no_provider' | 'invalid';
export interface SimulationStep { step: string; status: 'ok' | 'blocked' | 'warn' | 'skipped'; [k: string]: unknown }
export interface SimulationResult {
  steps: SimulationStep[];
  result: { outcome: SimulationOutcome; http_status: number; code?: string | null; policy_id?: string | null };
  tools_declared: string[];
}
export interface PolicyTestCase {
  id: string; agent_id: string; agent_name: string; name: string; messages: { role: string; content: string }[]; model: string | null;
  expected: 'allowed' | 'blocked' | 'oversight_required'; expected_pii: string[];
  last_result: 'pass' | 'fail' | 'error' | null; last_outcome: string | null; last_run_at: string | null; created_at: string;
}
export interface TestRunResult {
  total: number; passed: number; failed: number; errors: number;
  cases: { id: string; agent_name: string; name: string; expected: string; result: string; outcome: string | null; previous: string | null }[];
  regressions: { id: string; name: string }[];
}
export interface ProviderHealthCheck { id: string; checked_at: string; source: 'probe' | 'traffic' | 'manual'; ok: boolean; latency_ms: number | null; status_code: number | null; error: string | null; detail: Record<string, unknown> }
export interface FailoverAgent { agent_id: string; name: string; model: string; status: 'covered' | 'uncovered' | 'unaffected' | 'no_provider'; primary: { name: string } | null; fallback: { provider: { name: string }; model: string } | null; reason?: string }
export interface FailoverPlan { id?: string; provider_id: string; sensitivity: string; agents: FailoverAgent[]; summary: Record<string, number> }
export interface TraceStep { time: string; kind: string; [k: string]: unknown }
export interface CallTrace { calls: string[]; task_ids: string[]; steps: TraceStep[]; incidents: { id: string; number: string; title: string; severity: string; status: string }[] }

export interface Notification {
  id: string; kind: string; object_type: string | null; object_id: string | null; payload: Record<string, unknown>;
  read_at: string | null; sent_email_at: string | null; created_at: string;
}
// Raport wpływu, Prompt A (ekstrakcja) i Prompt B (przemapowanie) — 042
export interface CatalogExtraction {
  id: string; release_id: string; base_release_id: string | null; document_id: string; document_name: string; model: string;
  status: 'running' | 'done' | 'failed'; stats: Record<string, number>; error: string | null; items_count: number;
  created_by_name: string | null; created_at: string; finished_at: string | null;
}
export interface CatalogExtractionItem {
  id: string; extraction_id: string; position: number; requirement_key: string | null; change_kind: ChangeKind; article_ref: string;
  quote: string; quote_verified: boolean; requirement_title: string | null; requirement_text: string | null; risk_level: RiskLevel | null;
  addressee: Addressee; applies_when: Record<string, unknown>; effective_from: string | null; effective_to: string | null;
  confidence: 'high' | 'medium' | 'low'; note: string | null; review_status: 'proposed' | 'accepted' | 'edited' | 'rejected';
  review_note: string | null; reviewed_by_name: string | null; reviewed_at: string | null; requirement_id: string | null; created_at: string;
}
export interface RemapAction { owner_role: 'it' | 'business' | 'compliance'; title: string; due_date: string | null; accepted: boolean | null; action_id?: string }
export interface RemapItem {
  requirement_key: string; article_ref: string | null; title: string | null; change_kind: ChangeKind | null; deterministic: boolean;
  applies: boolean | 'unknown'; overridden: boolean; reason: string | null; declaration_action: 'keep' | 'revalidate' | 'new_gap' | 'closed';
  risk_review_suggested: boolean; risk_review_reason: string | null; actions: RemapAction[]; confidence: 'high' | 'medium' | 'low';
  decision: 'accepted' | 'changed_by_human' | null;
}
export interface RemapSuggestion {
  id: string; system_id: string; system_name: string; release_id: string; jurisdiction: string; release_version: string; release_title: string;
  model: string; status: 'pending_review' | 'applied' | 'dismissed'; items: RemapItem[]; stats: Record<string, number>; error: string | null;
  review_note: string | null; reviewed_by_name: string | null; reviewed_at: string | null; created_at: string; updated_at: string;
}
export interface RegulatoryOverview {
  needs_revalidation: number; pending_suggestions: number;
  latest: { release_id: string; jurisdiction: string; version: string; title: string; published_at: string | null; applied_at: string | null; systems_affected: number; new_gaps: number; revalidate: number; classification_review: number; remap_status: string } | null;
  announced: { jurisdiction: string; version: string; announced_at: string | null } | null;
}
export interface ReleaseRollout {
  id: string; tenant_id: string; tenant_slug: string; tenant_name: string; status: RolloutStatus; announced_at: string | null;
  applied_at: string | null; attempts: number; error: string | null; systems_total: number; deltas_total: number; updated_at: string;
  remap_status: 'none' | 'pending' | 'done' | 'failed' | 'skipped'; remap_error: string | null;
}

export interface RemediationAction {
  id: string; system_id: string; system_name: string; requirement_id: string | null; article_ref: string | null; risk_id: string | null;
  title: string; description: string | null; severity: Severity; status: ActionStatus; source: string;
  owner_user_id: string | null; owner_name: string | null; due_date: string | null; closure_note: string | null; closed_at: string | null;
  closed_by_name: string | null; created_at: string; updated_at: string; overdue: boolean;
}
export interface Risk {
  id: string; system_id: string; system_name: string; title: string; description: string | null; category: RiskCategory;
  likelihood: number; impact: number; score: number; treatment: RiskTreatment; status: RiskStatus;
  owner_user_id: string | null; owner_name: string | null; review_date: string | null; accepted_at: string | null;
  accepted_by_name: string | null; acceptance_note: string | null; created_at: string; updated_at: string; open_actions: number;
}
export interface EvidenceUpload {
  file: File; title: string; kind: EvidenceKind; description?: string; valid_until?: string; requirement_ids?: string[]; supersedes_id?: string;
}

/** Wysyłka pliku dowodu (multipart) — poza request(), bo bez Content-Type JSON. */
export async function uploadLegalDocument(sourceId: string, file: File, versionDate?: string, note?: string): Promise<LegalDocument> {
  const fd = new FormData(); fd.append('file', file);
  if (versionDate) fd.append('version_date', versionDate);
  if (note) fd.append('note', note);
  const headers = await authHeaders(); delete headers['Content-Type'];
  const r = await fetch(`${API}/platform/catalog/sources/${sourceId}/documents`, { method: 'POST', headers, body: fd, cache: 'no-store' });
  if (r.status === 401) { handle401(); throw new Error('HTTP 401'); }
  if (!r.ok) { const err = await r.json().catch(() => ({})); throw new Error(errorDetail(err) ?? `POST document → ${r.status}`); }
  return r.json();
}
export async function downloadImpactReport(r: ComplianceChangeRelease): Promise<void> {
  const headers = await authHeaders(); delete headers['Content-Type'];
  const res = await fetch(`${API}/compliance/changes/releases/${r.id}/report.pdf`, { headers, cache: 'no-store' });
  if (!res.ok) throw new Error(`report → ${res.status}`);
  const blob = await res.blob(); const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = `govai-impact-${r.jurisdiction}-${r.version}.pdf`; document.body.appendChild(a); a.click();
  a.remove(); URL.revokeObjectURL(url);
}
export async function downloadLegalDocument(d: LegalDocument): Promise<void> {
  const headers = await authHeaders(); delete headers['Content-Type'];
  const r = await fetch(`${API}/platform/catalog/documents/${d.id}/download`, { headers, cache: 'no-store' });
  if (!r.ok) throw new Error(`download → ${r.status}`);
  const blob = await r.blob(); const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = d.file_name; document.body.appendChild(a); a.click();
  a.remove(); URL.revokeObjectURL(url);
}

export async function uploadEvidence(systemId: string, u: EvidenceUpload): Promise<Evidence> {
  const fd = new FormData();
  fd.append('file', u.file); fd.append('title', u.title); fd.append('kind', u.kind);
  if (u.description) fd.append('description', u.description);
  if (u.valid_until) fd.append('valid_until', u.valid_until);
  if (u.requirement_ids?.length) fd.append('requirement_ids', u.requirement_ids.join(','));
  if (u.supersedes_id) fd.append('supersedes_id', u.supersedes_id);
  const headers = await authHeaders(); delete headers['Content-Type'];
  const r = await fetch(`${API}/ai-systems/${systemId}/evidence`, { method: 'POST', headers, body: fd, cache: 'no-store' });
  if (r.status === 401) { handle401(); throw new Error('HTTP 401'); }
  if (!r.ok) { const err = await r.json().catch(() => ({})); throw new Error(errorDetail(err) ?? `POST evidence → ${r.status}`); }
  return r.json();
}

/** Pobranie pliku dowodu z tokenem (adres API nie przyjmuje tokenu w URL). */
export async function downloadCommitteePackPdf(committeeId: string, s: CommitteeSnapshot): Promise<void> {
  const headers = await authHeaders(); delete headers['Content-Type'];
  const r = await fetch(`${API}/committees/${committeeId}/snapshots/${s.id}/pdf`, { headers, cache: 'no-store' });
  if (!r.ok) throw new Error(`pdf → ${r.status}`);
  const blob = await r.blob(); const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = `govai-committee-pack-${s.created_at.slice(0, 10)}.pdf`;
  document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
}

export async function downloadSnapshotPdf(kind: WorkspaceKind, s: Snapshot): Promise<void> {
  const headers = await authHeaders(); delete headers['Content-Type'];
  const r = await fetch(`${API}/workspace/${kind}/snapshots/${s.id}/pdf`, { headers, cache: 'no-store' });
  if (!r.ok) throw new Error(`pdf → ${r.status}`);
  const blob = await r.blob(); const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = `govai-${kind}-pack-${s.created_at.slice(0, 10)}.pdf`;
  document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
}

export async function downloadEvidence(systemId: string, e: Evidence): Promise<void> {
  const headers = await authHeaders(); delete headers['Content-Type'];
  const r = await fetch(`${API}/ai-systems/${systemId}/evidence/${e.id}/download`, { headers, cache: 'no-store' });
  if (!r.ok) throw new Error(`download → ${r.status}`);
  const blob = await r.blob(); const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = e.file_name; document.body.appendChild(a); a.click();
  a.remove(); URL.revokeObjectURL(url);
}


export interface UsageRow {
  key: string; label: string; cost_eur: number; calls: number;
  tokens_in: number; tokens_out: number; blocked: number;
}

export interface AgentBudget {
  agent_id: string; agent_name: string; agent_status: string; risk_level: string;
  monthly_budget_eur: number; cost_alert_threshold_eur: number; effective_threshold_eur: number;
  budget_enforcement: BudgetEnforcement; budget_notify_emails: string[];
  // odporność (045): przełączenie na kolejnego dostawcę przy awarii
  failover_allowed?: boolean;
  owner_email: string; technical_contact_email: string | null;
  month_spend_eur: number; month_calls: number; month_budget_blocked: number;
  percent_used: number | null; forecast_eur: number; state: BudgetState;
}

export interface UsageReport {
  period: { from: string; to: string; bucket: 'hour' | 'day' };
  totals: { cost_eur: number; calls: number; tokens_in: number; tokens_out: number; blocked: number;
            budget_blocked: number; errors: number; avg_latency_ms: number };
  timeseries: { bucket: string; cost_eur: number; calls: number; blocked: number }[];
  // agents: agent_id ('' = zdarzenia bez agenta) → koszt i wywołania w przedziale
  timeseries_by_agent: { bucket: string; agents: Record<string, { cost_eur: number; calls: number }> }[];
  breakdowns: { agent: UsageRow[]; feature: UsageRow[]; client: UsageRow[]; model: UsageRow[] };
  filters: { agents: { id: string; name: string; status: string }[]; features: string[]; clients: string[] };
  budgets: AgentBudget[];
  month: string;
}

export interface BudgetAlert {
  id: number; agent_id: string; agent_name: string; period: string; level: 'threshold' | 'exceeded';
  spend_eur: number; budget_eur: number; threshold_eur: number | null; enforcement: BudgetEnforcement;
  recipients: string[]; delivery: 'pending' | 'sent' | 'partial' | 'failed' | 'not_configured' | 'no_recipients';
  created_at: string;
}

// Ład (047): wątki opinii i pytań, rejestr decyzji, zobowiązania, komitety
export type ThreadObject = 'ai_system' | 'risk' | 'incident' | 'obligation' | 'evidence' | 'lifecycle_request' | 'snapshot'
  | 'kri_breach' | 'remediation_action' | 'decision' | 'committee';
export type ThreadKind = 'question' | 'challenge' | 'independent_opinion' | 'comment';
export type Stance = 'concur' | 'qualified' | 'dissent';
export interface ThreadPost { id: string; author_id: string | null; author_name: string | null; author_role_snapshot: string | null; body: string; created_at: string }
export interface Thread {
  id: string; object_type: ThreadObject; object_id: string; system_id: string | null; system_name: string | null; kind: ThreadKind;
  is_board_question: boolean; stance: Stance | null; title: string; status: 'open' | 'answered' | 'closed';
  addressed_to: string | null; addressed_user_id: string | null; addressed_user_name: string | null;
  addressed_committee_id: string | null; addressed_committee_name: string | null; due_date: string | null; overdue: boolean;
  created_by: string | null; created_by_name: string | null; created_at: string; closed_at: string | null; updated_at: string;
  posts_count: number; first_body: string | null; last_answer: string | null; last_answer_by: string | null;
  posts?: ThreadPost[]; can_post?: boolean; can_close?: boolean; mine?: boolean;
}
export type DecisionBody = 'management' | 'risk_committee' | 'board' | 'audit_committee';
export interface Decision {
  id: string; seq: number; number: string; title: string; context: string | null; recommendation: string | null;
  alternatives: { title: string; note?: string | null }[]; body: DecisionBody; committee_id: string | null; committee_name: string | null;
  decided_at: string; outcome: 'approved' | 'rejected' | 'deferred'; rationale: string | null;
  related: { object_type: string; object_id: string }[]; system_id: string | null; system_name: string | null;
  supersedes_id: string | null; superseded_by: string | null; recorded_by_name: string | null; created_at: string;
  commitments_total: number; commitments_open: number; commitments?: Commitment[];
}
export interface LifecycleDecision { id: string; system_id: string; system_name: string; target_stage: string; outcome: 'approved' | 'rejected'; decided_at: string; risk_level: RiskLevel }
export type CommitmentStatus = 'open' | 'in_progress' | 'done' | 'cancelled';
export interface Commitment {
  id: string; title: string; description: string | null; decision_id: string | null; decision_seq: number | null; decision_title: string | null;
  thread_id: string | null; thread_title: string | null; owner_user_id: string | null; owner_name: string | null; due_date: string | null;
  status: CommitmentStatus; evidence_id: string | null; evidence_title: string | null; closure_note: string | null; overdue: boolean;
  created_at: string; closed_at: string | null;
}
export type CommitteeMandate = 'risk' | 'audit' | 'ai_ethics' | 'board' | 'custom';
export interface Committee {
  id: string; name: string; mandate: CommitteeMandate; description: string | null; member_ids: string[]; chair_user_id: string | null;
  chair_name: string | null; cadence: string | null; blocks: string[]; system_filter: 'all' | 'high_risk'; is_default: boolean;
  last_pack_at: string | null; open_threads: number;
}
export interface Governance {
  questions: Thread[]; questions_open: number; opinions: Thread[]; opinions_dissent: number; decisions: Decision[];
  commitments: Commitment[]; commitments_summary: { open: number; overdue: number; done_90d: number }; committees?: Committee[];
}
export interface CommitteeSnapshot extends Omit<Snapshot, 'kind'> { kind: 'committee'; committee_id: string | null }

// Uprawnienia narzędzi agenta (050): tryb, polityka, wnioski z akceptacją, narzędzia obserwowane w ruchu
export type ToolMode = 'off' | 'monitor' | 'enforce';
export type ToolAccess = 'read' | 'write' | 'execute';
export type ToolDecision = 'allow' | 'deny' | 'approval_required';
export interface ToolPolicyEntry { id: string; tool_name: string; access: ToolAccess; decision: ToolDecision; note: string | null; approved_at: string | null; approved_by_name: string | null }
export interface ToolChange {
  id: string; agent_id: string; agent_name: string; status: 'pending' | 'approved' | 'rejected' | 'cancelled';
  change: { set?: { tool_name: string; access: ToolAccess; decision: ToolDecision; note?: string | null }[]; remove?: string[]; mode?: ToolMode; default?: 'allow' | 'deny' };
  previous: { mode?: ToolMode; default?: 'allow' | 'deny' } | null; note: string | null;
  requested_by: string | null; requested_by_name: string | null; decided_by_name: string | null; decided_at: string | null;
  decision_note: string | null; created_at: string;
}
export interface ToolsState {
  agent_id: string; agent_name: string; mode: ToolMode; default: 'allow' | 'deny'; policies: ToolPolicyEntry[];
  pending: ToolChange[]; history: ToolChange[]; lgw_min_version: string; outdated_gateways: { name: string; gateway_version: string }[];
  can_manage: boolean; can_approve: boolean;
}
export interface ToolsObserved {
  days: number; block_days: number;
  tools: { tool_name: string; declared: number; called: number; last_seen: string | null; in_policy: boolean }[];
  would_block: { tool_name: string; kind: string; count: number; last_seen: string | null }[];
}
export interface ToolsOverview {
  by_mode: Partial<Record<ToolMode, number>>;
  agents: { id: string; name: string; status: string; mode: ToolMode; default: 'allow' | 'deny'; policies: number; pending: number }[];
  pending: ToolChange[];
  unreviewed: { agent_id: string; agent_name: string; tool_name: string; reason: 'not_in_policy' | 'write_execute_unapproved'; access: ToolAccess | null }[];
  lgw_min_version: string;
}

// Tożsamości agentów (051): efektywne uprawnienia, poświadczenia, ustalenia najmniejszych uprawnień, wnioski, historia
export type CredentialStatus = 'active' | 'rotating' | 'pending' | 'suspended' | 'rotated' | 'expired' | 'revoked' | 'rejected';
export interface AccessCredential {
  id: string; type: 'api_key' | 'client_certificate' | 'workload_identity'; name: string; status: CredentialStatus;
  prefix?: string; agent_id?: string | null; agent_name?: string | null; direct?: boolean; pilot?: boolean;
  environment: string | null; owner_user_id: string | null; owner_name: string | null; expires_at: string | null;
  last_used_at?: string | null; created_at: string | null; rotated_at?: string | null;
  issuer?: string | null; subject?: string | null; audience?: string | null; cert_thumbprint?: string | null; verified_by_gateway?: boolean;
}
export interface AccessFinding { code: string; severity: 'critical' | 'major' | 'minor'; action: string; params: Record<string, string | number> }
export interface AccessRequest {
  id: string; agent_id: string; agent_name: string; kind: 'key_activation' | 'models' | 'pii_mode'; change: Record<string, unknown>;
  previous: Record<string, unknown>; api_key_id: string | null; note: string | null; status: string; requested_by: string | null;
  requested_by_name: string | null; decided_by_name: string | null; decided_at: string | null; decision_note: string | null; created_at: string;
}
// Odkrywanie systemów AI (052, etap 3c): skan Local Gateway w Azure klienta — tylko metadane
export type DiscoveryCoverage = 'unmanaged' | 'known' | 'monitored' | 'controlled';
export type DiscoveryStatus = 'new' | 'linked' | 'ignored' | 'gone';
export interface DiscoveredDeployment { name: string; model: string | null; version: string | null; format: string | null; sku: string | null; capacity: number | null }
// ── Wartość biznesowa (054; CEO-02/03) ─────────────────────────────────────────────────────────────────────
export type ValueBenefitKind = 'cash_savings' | 'released_capacity' | 'additional_revenue' | 'avoided_losses';
export type ValueCostKind = 'licences' | 'development' | 'run_and_support' | 'staff' | 'infrastructure' | 'other';
export type ValueRecommendation = 'accelerate' | 'control' | 'reassess' | 'stop';
export interface ValueBenefitLine { kind: ValueBenefitKind; description: string; annual_amount: number; hours_per_year?: number | null }
export interface ValueCostLine { kind: ValueCostKind; description: string; amount: number; recurrence: 'one_off' | 'annual' }
export interface ValueMetrics {
  annual_benefit: number; annual_recurring_cost: number; one_off_cost: number; annual_cost: number; annual_net: number;
  roi_pct: number | null; payback_months: number | null; benefit_by_kind: Record<ValueBenefitKind, number>;
  horizon_years: number; horizon_net: number;
}
export interface ValueCase {
  id: string; system_id: string; system_name?: string; version: number; status: 'draft' | 'submitted' | 'validated' | 'rejected';
  summary: string | null; assumptions: string | null; horizon_years: number; created_at: string; updated_at: string;
  submitted_by: string | null; submitted_by_name: string | null; submitted_at: string | null;
  validated_by: string | null; validated_by_name: string | null; validated_at: string | null; validation_note: string | null;
  benefits: ValueBenefitLine[]; costs: ValueCostLine[]; metrics: ValueMetrics;
}
export interface ValueActual {
  id: string; system_id: string; system_name?: string; period: string; benefit_amount: number; cost_amount: number; note: string | null;
  status: 'pending' | 'validated' | 'rejected'; recorded_by: string | null; recorded_by_name: string | null; recorded_at: string;
  validated_by_name: string | null; validated_at: string | null; validation_note: string | null;
}
export interface ValueModelUsage { cost_eur_90d: number; annual_eur: number; annual: number }
export interface SystemValue {
  system_id: string; system_name: string; currency: string; org_unit_id: string | null;
  current: ValueCase | null; validated: ValueCase | null;
  versions: { id: string; version: number; status: ValueCase['status']; created_at: string; validated_at: string | null; validated_by_name: string | null }[];
  actuals: ValueActual[]; model_usage: ValueModelUsage; can_manage: boolean; can_validate: boolean;
}
export interface ValuePortfolioItem {
  system_id: string; name: string; lifecycle_stage: string; risk_tier: string | null; org_unit_id: string | null; org_unit_name: string | null;
  validated_version: number | null; latest_version: number | null; latest_status: ValueCase['status'] | null;
  metrics: ValueMetrics | null; max_risk_score: number; risks_over_limit: number; critical_incidents: number; critical_kri_breaches: number;
  model_usage: ValueModelUsage; actuals: { benefit: number; cost: number; quarters: number } | null;
  last_decision: { id: string; seq: number; title: string } | null;
  value_level: 'high' | 'low' | 'unknown'; risk_level: 'high' | 'within_limits'; recommendation: ValueRecommendation;
  risk_override: boolean; reasons: string[];
}
export interface ValueSummary {
  systems: number; with_validated_case: number; without_case: number; annual_benefit: number; annual_cost: number; annual_net: number;
  model_usage_annual: number; realised_benefit: number; realised_cost: number; risk_overrides: number;
  by_recommendation: Record<ValueRecommendation, number>;
}
export interface ValuePortfolio {
  currency: string; risk_score_limit: number; high_roi_pct: number; items: ValuePortfolioItem[]; summary: ValueSummary;
  by_org_unit: { org_unit_id: string | null; name: string | null; systems: number; annual_benefit: number; annual_cost: number; annual_net: number }[];
  can_manage: boolean; can_validate: boolean; can_decide: boolean;
}
export interface ValueWorkspace extends ValueSummary {
  currency: string; pending_validations: number;
  items?: { system_id: string; name: string; recommendation: ValueRecommendation; risk_override: boolean; value_level: string; risk_level: string; annual_net: number | null; roi_pct: number | null }[];
}
export interface OrgUnit { id: string; code: string; name: string; parent_id: string | null }
export interface ValueCaseInput {
  summary?: string | null; assumptions?: string | null; horizon_years: number; benefits: ValueBenefitLine[]; costs: ValueCostLine[];
  org_unit_id?: string | null; set_org_unit?: boolean;
}

export interface DiscoveredResource {
  id: string; source: 'azure'; resource_id: string; resource_type: string; kind: string | null; name: string;
  location: string | null; subscription_id: string | null; resource_group: string | null; endpoint: string | null;
  endpoint_host: string | null; public_network_access: string | null; private_endpoints: number; local_auth_enabled: boolean | null;
  created_in_azure_at: string | null; deployments: DiscoveredDeployment[]; tags: Record<string, string>;
  first_seen_at: string; last_seen_at: string; status: DiscoveryStatus; note: string | null;
  ai_system_id: string | null; ai_system_name: string | null; provider_id: string | null; provider_name: string | null;
  gateway_id: string | null; gateway_name: string | null; decided_at: string | null; decided_by_name: string | null;
  matched_provider: { provider_id: string; name: string; traffic: boolean } | null;
  coverage: DiscoveryCoverage; security_finding: boolean;
}
export interface DiscoveryRun {
  id: string; gateway_id: string | null; gateway_name: string | null; scopes: string[]; scanned_scopes: string[];
  errors: { scope: string; code: string }[]; started_at: string | null; finished_at: string | null; received_at: string;
  status: 'receiving' | 'completed' | 'partial' | 'failed'; resources_total: number; new_resources: number; gone_resources: number;
}
export interface DiscoveryGateway {
  id: string; name: string; gateway_version: string | null; discovery_enabled: boolean; discovery_scopes: number;
  discovery_last_run: string | null; last_seen_at: string | null; version_ok: boolean; can_scan: boolean;
}
export interface DiscoverySummary {
  resources: number; coverage: Record<DiscoveryCoverage, number>; systems_without_resource: number;
  security_findings: number; unmanaged: number;
}
export interface DiscoveryOverview { summary: DiscoverySummary; resources: DiscoveredResource[]; runs: DiscoveryRun[]; gateways: DiscoveryGateway[]; can_scan: boolean }

export interface AgentAccess {
  agent: { id: string; name: string; status: string; risk_level: string; lifecycle_stage: string | null; system_name: string | null;
           owner_user_id: string | null; owner_name: string | null; technical_contact_email: string | null };
  models: { default: string | null; allowed: string[]; used: { model: string; calls: number; last_at: string | null }[]; unused: string[] };
  providers: { id: string; name: string; type: string; models: string[]; max_data_sensitivity: string; healthy: boolean; platform: boolean }[];
  data: { max_sensitivity: string | null; pii_mode: string | null; pii_profile: boolean; requires_oversight: boolean };
  tools: { mode: string; default: string; total: number; write_execute: number; denied: number };
  budget: { monthly_eur: number | null; enforcement: string | null };
  credentials: AccessCredential[]; shared_keys: AccessCredential[]; feature_rules: number; requires_approval: boolean;
  findings: AccessFinding[]; pending_requests: AccessRequest[];
}
export interface AccessHistoryItem { at: string; source: 'access' | 'tools' | 'lifecycle'; kind: string; detail: Record<string, unknown>; ref: string | null; actor_name: string | null }
export interface AccessActivity { api_key_id: string | null; prefix: string | null; key_name: string | null; gateway: string | null; calls: number; blocked: number; last_at: string | null }
export interface AccessOverview {
  totals: { critical: number; major: number; minor: number };
  agents: { id: string; name: string; status: string; lifecycle_stage: string | null; keys: number; findings: AccessFinding[]; worst: 'critical' | 'major' | 'minor' | null }[];
  keys_overdue_rotation: AccessCredential[]; shared_keys: AccessCredential[]; pending: AccessRequest[]; key_max_age_days: number;
}

// Integracje (053): webhooki zdarzeń i Microsoft Sentinel
export type IntegrationSeverity = 'info' | 'low' | 'medium' | 'high' | 'critical';
export interface IntegrationEventType { type: string; severity: IntegrationSeverity; subject: string; example: Record<string, unknown> }
export interface WebhookEndpoint {
  id: string; name: string; url: string; enabled: boolean; event_types: string[]; min_severity: IntegrationSeverity;
  secret_set: boolean; secret_last4: string; rotation_overlap_until: string | null; consecutive_failures: number;
  disabled_reason: string | null; disabled_at: string | null; last_success_at: string | null; last_failure_at: string | null;
  pending: number; failed_24h: number; created_at: string | null; secret?: string;
}
export interface WebhookInput { name: string; url: string; event_types: string[]; min_severity: IntegrationSeverity }
export interface WebhookDelivery {
  id: string; event_id: string; event_type: string; status: 'pending' | 'delivered' | 'failed' | 'cancelled';
  attempts: number; next_attempt_at: string | null; first_attempt_at: string | null; delivered_at: string | null;
  status_code: number | null; error: string | null; response_snippet: string | null; is_test: boolean; created_at: string | null;
}
export interface SentinelConnector {
  id: string; kind: 'sentinel'; enabled: boolean; dce_url: string | null; dcr_immutable_id: string | null; stream_name: string;
  entra_tenant_id: string | null; client_id: string | null; authority_host: string; secret_set: boolean; secret_last4: string | null;
  event_types: string[] | null; min_severity: IntegrationSeverity; cursor_seq: number; sent_total: number;
  last_success_at: string | null; last_error: string | null; last_error_at: string | null; consecutive_failures: number;
}
export interface SentinelInput {
  enabled: boolean; dce_url: string; dcr_immutable_id: string; stream_name: string; entra_tenant_id: string; client_id: string;
  client_secret: string | null; authority_host: string | null; event_types: string[] | null; min_severity: IntegrationSeverity;
}
export interface IntegrationsOverview {
  webhooks: { webhooks_total: number; webhooks_disabled: number; pending: number; failed_24h: number; delivered_24h: number };
  sentinel: SentinelConnector | null; allow_private_targets: boolean;
  audit: { id: string; action: string; target_type: string; target_id: string | null; detail: Record<string, unknown>; actor_name: string | null; created_at: string | null }[];
}

export const api = {
  value: {
    forSystem: (systemId: string) => get<SystemValue>(`/ai-systems/${systemId}/value`),
    save: (systemId: string, body: ValueCaseInput) => put<ValueCase>(`/ai-systems/${systemId}/value`, body),
    submit: (systemId: string) => post<ValueCase>(`/ai-systems/${systemId}/value/submit`),
    deleteDraft: (systemId: string) => del<void>(`/ai-systems/${systemId}/value/draft`),
    recordActual: (systemId: string, body: { period: string; benefit_amount: number; cost_amount: number; note?: string | null }) =>
      post<ValueActual>(`/ai-systems/${systemId}/value/actuals`, body),
    decideCase: (caseId: string, outcome: 'validated' | 'rejected', note?: string) => post<ValueCase>(`/value/cases/${caseId}/decision`, { outcome, note }),
    decideActual: (actualId: string, outcome: 'validated' | 'rejected', note?: string) => post<ValueActual>(`/value/actuals/${actualId}/decision`, { outcome, note }),
    validations: () => get<{ currency: string; cases: ValueCase[]; actuals: ValueActual[]; can_validate: boolean }>('/value/validations'),
    portfolio: () => get<ValuePortfolio>('/value/portfolio'),
    orgUnits: () => get<OrgUnit[]>('/value/org-units'),
    createOrgUnit: (code: string, name: string) => post<OrgUnit>('/value/org-units', { code, name }),
  },
  discovery: {
    overview: () => get<DiscoveryOverview>('/discovery'),
    resource: (id: string) => get<DiscoveredResource>(`/discovery/resources/${id}`),
    link: (id: string, body: { ai_system_id: string; note?: string }) => post<DiscoveredResource>(`/discovery/resources/${id}/link`, body),
    createSystem: (id: string, body: { name?: string; note?: string }) => post<{ ai_system_id: string; resource: DiscoveredResource }>(`/discovery/resources/${id}/create-system`, body),
    createProvider: (id: string, body: { name?: string; max_data_sensitivity?: string }) => post<{ provider_id: string; resource: DiscoveredResource }>(`/discovery/resources/${id}/create-provider`, body),
    ignore: (id: string, note: string) => post<DiscoveredResource>(`/discovery/resources/${id}/ignore`, { note }),
    scan: (gatewayId?: string) => post<{ commands: { gateway_id: string; command_id: string }[] }>('/discovery/scan', gatewayId ? { gateway_id: gatewayId } : {}),
    forSystem: (systemId: string) => get<DiscoveredResource[]>(`/ai-systems/${systemId}/discovered-resources`),
  },
  access: {
    get: (agentId: string) => get<AgentAccess>(`/agents/${agentId}/access`),
    history: (agentId: string) => get<AccessHistoryItem[]>(`/agents/${agentId}/access/history`),
    activity: (agentId: string) => get<AccessActivity[]>(`/agents/${agentId}/access/activity`),
    overview: () => get<AccessOverview>('/access/overview'),
    addCredential: (agentId: string, body: { kind: 'client_certificate' | 'workload_identity'; name: string; cert_thumbprint?: string; issuer?: string; subject?: string; audience?: string }) =>
      post<{ id: string }>(`/agents/${agentId}/credentials`, body),
    revokeCredential: (agentId: string, id: string) => post<{ status: string }>(`/agents/${agentId}/credentials/${id}/revoke`),
    rotate: (keyId: string) => post<{ key: string; id: string; key_prefix: string; old_key_id: string; overlap_hours: number }>(`/auth/api-keys/${keyId}/rotate`),
    suspend: (keyId: string) => post<AccessCredential>(`/auth/api-keys/${keyId}/suspend`),
    reactivate: (keyId: string) => post<AccessCredential | { status: string; request_id: string }>(`/auth/api-keys/${keyId}/reactivate`),
    revokeKey: (keyId: string) => del<{ message: string }>(`/auth/api-keys/${keyId}`),
    approve: (id: string, note?: string) => post<AccessRequest>(`/access/requests/${id}/approve`, { note }),
    reject: (id: string, note?: string) => post<AccessRequest>(`/access/requests/${id}/reject`, { note }),
  },
  tools: {
    get: (agentId: string) => get<ToolsState>(`/agents/${agentId}/tools`),
    observed: (agentId: string) => get<ToolsObserved>(`/agents/${agentId}/tools/observed`),
    request: (agentId: string, body: { set?: { tool_name: string; access: ToolAccess; decision: ToolDecision; note?: string }[]; remove?: string[]; mode?: ToolMode; default?: 'allow' | 'deny'; note?: string }) =>
      post<ToolChange>(`/agents/${agentId}/tools/changes`, body),
    approve: (id: string, note?: string) => post<ToolChange>(`/tools/changes/${id}/approve`, { note }),
    reject: (id: string, note?: string) => post<ToolChange>(`/tools/changes/${id}/reject`, { note }),
    cancel: (id: string) => post<ToolChange>(`/tools/changes/${id}/cancel`),
    overview: () => get<ToolsOverview>('/tools/overview'),
  },
  threads: {
    list: (params: { object_type?: ThreadObject; object_id?: string; kind?: ThreadKind; board?: boolean } = {}) => {
      const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== '' && v !== false).map(([k, v]) => [k, String(v)])).toString();
      return get<{ items: Thread[]; can_post: boolean; can_board_question: boolean; can_opinion: boolean }>(`/threads${q ? `?${q}` : ''}`);
    },
    mine: () => get<{ items: Thread[] }>('/threads/mine'),
    get: (id: string) => get<Thread>(`/threads/${id}`),
    create: (body: { object_type: ThreadObject; object_id: string; kind: ThreadKind; title: string; body: string; stance?: Stance;
      addressed_to?: string; addressed_user_id?: string; addressed_committee_id?: string; due_date?: string }) => post<Thread>('/threads', body),
    post: (id: string, body: string) => post<Thread>(`/threads/${id}/posts`, { body }),
    close: (id: string) => post<Thread>(`/threads/${id}/close`),
  },
  decisions: {
    list: () => get<{ items: Decision[]; lifecycle: LifecycleDecision[]; can_record: boolean }>('/decisions'),
    get: (id: string) => get<Decision>(`/decisions/${id}`),
    create: (body: Partial<Decision> & { title: string; body: DecisionBody; outcome: Decision['outcome'] }) => post<Decision>('/decisions', body),
  },
  commitments: {
    list: (open = false) => get<{ items: Commitment[]; summary: Governance['commitments_summary']; can_create: boolean }>(`/commitments${open ? '?open=true' : ''}`),
    create: (body: { title: string; description?: string; decision_id?: string; thread_id?: string; owner_user_id?: string; due_date?: string }) => post<Commitment>('/commitments', body),
    update: (id: string, body: { status: CommitmentStatus; evidence_id?: string; closure_note?: string }) => patch<Commitment>(`/commitments/${id}`, body),
  },
  committees: {
    list: () => get<{ items: Committee[]; users: { id: string; name: string }[]; can_manage: boolean; mandates: CommitteeMandate[]; blocks: string[] }>('/committees'),
    create: (body: Partial<Committee>) => post<Committee>('/committees', body),
    update: (id: string, body: Partial<Committee>) => patch<Committee>(`/committees/${id}`, body),
    remove: (id: string) => del<{ deleted: boolean }>(`/committees/${id}`),
    view: (id: string) => get<Workspace & { committee: Committee; governance: Governance }>(`/committees/${id}/view`),
    packs: (id: string) => get<{ items: CommitteeSnapshot[]; can_create: boolean }>(`/committees/${id}/snapshots`),
    createPack: (id: string, body: { title?: string }) => post<CommitteeSnapshot>(`/committees/${id}/snapshots`, body),
  },
  incidents: {
    list: (params: { status?: string; severity?: string; kind?: string; system_id?: string; open?: boolean } = {}) => {
      const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== '' && v !== false).map(([k, v]) => [k, String(v)])).toString();
      return get<{ items: Incident[]; can_manage: boolean; can_close: boolean }>(`/incidents${q ? `?${q}` : ''}`);
    },
    get: (id: string) => get<Incident>(`/incidents/${id}`),
    create: (body: Partial<Incident> & { title: string; severity: IncidentSeverity }) => post<Incident>('/incidents', body),
    update: (id: string, body: Partial<Incident>) => patch<Incident>(`/incidents/${id}`, body),
    transition: (id: string, body: { status: IncidentStatus; note?: string; closure_evidence_id?: string }) => post<Incident>(`/incidents/${id}/transition`, body),
    escalate: (id: string, to: 'cro' | 'ceo', note?: string) => post<Incident>(`/incidents/${id}/escalate`, { to, note }),
    contain: (id: string, agent_id: string, note?: string) => post<Incident & { containment: { agent_name: string; new_status: string } }>(`/incidents/${id}/contain`, { agent_id, note }),
    release: (id: string, note?: string) => post<Incident>(`/incidents/${id}/release`, { note }),
    addAction: (id: string, body: { title: string; description?: string; severity?: Severity; owner_user_id?: string; due_date?: string; system_id?: string }) => post<Incident>(`/incidents/${id}/actions`, body),
  },
  kris: {
    list: (category?: string) => get<{ items: Kri[]; definitions: Record<string, { category: string; unit: string; window: string; direction: string }>; can_manage: boolean }>(`/kris${category ? `?category=${category}` : ''}`),
    overview: (category?: string) => get<{ items: Kri[]; breaches_open: KriBreach[] }>(`/kris/overview${category ? `?category=${category}` : ''}`),
    breaches: (status?: string, days = 30) => get<{ items: KriBreach[]; can_triage: boolean }>(`/kris/breaches?days=${days}${status ? `&status=${status}` : ''}`),
    history: (id: string) => get<{ kri: Kri; values: { computed_at: string; value: number; status: KriStatus }[]; breaches: KriBreach[] }>(`/kris/${id}/history`),
    create: (body: Partial<Kri> & { code: KriCode; name: string }) => post<Kri>('/kris', body),
    update: (id: string, body: Partial<Kri>) => patch<Kri>(`/kris/${id}`, body),
    delete: (id: string) => del(`/kris/${id}`),
    acknowledge: (id: string, note?: string) => post<KriBreach>(`/kris/breaches/${id}/acknowledge`, { note }),
    resolve: (id: string, note?: string) => post<KriBreach>(`/kris/breaches/${id}/resolve`, { note }),
    toIncident: (id: string, note?: string) => post<{ incident_id: string; breach: KriBreach }>(`/kris/breaches/${id}/incident`, { note }),
  },
  notifications: {
    list: (limit = 50, offset = 0, unreadOnly = false) => get<{ items: Notification[]; unread: number; limit: number; offset: number }>(`/notifications?limit=${limit}&offset=${offset}${unreadOnly ? '&unread_only=true' : ''}`),
    unreadCount: () => get<{ unread: number }>('/notifications/unread-count'),
    read: (id: string) => post<{ ok: boolean }>(`/notifications/${id}/read`, {}),
    readAll: () => post<{ marked: number }>('/notifications/read-all', {}),
  },
  regulatory: {
    changes: (params: { system_id?: string; release_id?: string } = {}) => {
      const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v) as [string, string][]).toString();
      return get<{ releases: ComplianceChangeRelease[]; items: ComplianceDelta[]; pending_suggestions: number }>(`/compliance/changes${q ? `?${q}` : ''}`);
    },
    remap: (status?: string) => get<{ items: RemapSuggestion[]; can_review: boolean }>(`/compliance/remap${status ? `?status=${status}` : ''}`),
    systemRemap: (systemId: string) => get<{ items: RemapSuggestion[]; can_review: boolean }>(`/ai-systems/${systemId}/compliance/remap`),
    applyRemap: (id: string, body: { requirement_keys?: string[]; min_confidence?: 'high' | 'medium' | 'low'; note?: string }) => post<RemapSuggestion>(`/compliance/remap/${id}/apply`, body),
    dismissRemap: (id: string, note: string) => post<RemapSuggestion>(`/compliance/remap/${id}/dismiss`, { note }),
  },
  aiSystems: {
    list: (params: Record<string, string> = {}) =>
      get<AiSystem[]>(`/ai-systems${Object.keys(params).length ? `?${new URLSearchParams(params)}` : ''}`),
    get: (id: string) => get<AiSystemDetail>(`/ai-systems/${id}`),
    create: (body: Partial<AiSystemPassport> & { name: string }) => post<AiSystemDetail>('/ai-systems', body),
    update: (id: string, body: Partial<AiSystemPassport>) => patch<AiSystemDetail>(`/ai-systems/${id}`, body),
    moveAgent: (id: string, agentId: string) => post<AiSystemDetail>(`/ai-systems/${id}/agents`, { agent_id: agentId }),
    delete: (id: string) => del(`/ai-systems/${id}`),
    lifecycle: (id: string) => get<SystemLifecycle>(`/ai-systems/${id}/lifecycle`),
    requestStage: (id: string, target: LifecycleTarget, note?: string) =>
      post<SystemLifecycle>(`/ai-systems/${id}/lifecycle/requests`, { target_stage: target, note }),
    decide: (id: string, requestId: string, gate: string, decision: GateDecision, comment?: string) =>
      post<SystemLifecycle>(`/ai-systems/${id}/lifecycle/requests/${requestId}/decisions`, { gate, decision, comment }),
    cancelRequest: (id: string) => post<SystemLifecycle>(`/ai-systems/${id}/lifecycle/cancel`),
    pending: () => get<PendingApproval[]>('/ai-systems/lifecycle/pending'),
    lifecycleSettings: () => get<LifecycleSettings>('/ai-systems/lifecycle/settings'),
    // ocena i dowody (037)
    obligations: (id: string) => get<Obligations>(`/ai-systems/${id}/obligations`),
    declare: (id: string, reqId: string, status: DeclaredStatus, note?: string) => put<Obligations>(`/ai-systems/${id}/obligations/${reqId}`, { status, note }),
    validate: (id: string, reqId: string, status: 'validated' | 'rejected', note?: string) => post<Obligations>(`/ai-systems/${id}/obligations/${reqId}/validate`, { status, note }),
    evidence: (id: string, history = false) => get<Evidence[]>(`/ai-systems/${id}/evidence${history ? '?history=true' : ''}`),
    linkEvidence: (id: string, eid: string, requirementIds: string[]) => put<Evidence>(`/ai-systems/${id}/evidence/${eid}/requirements`, { requirement_ids: requirementIds }),
    reviewEvidence: (id: string, eid: string, status: 'accepted' | 'rejected', note?: string) => post<Evidence>(`/ai-systems/${id}/evidence/${eid}/review`, { status, note }),
    withdrawEvidence: (id: string, eid: string) => post<Evidence>(`/ai-systems/${id}/evidence/${eid}/withdraw`),
    actions: (id: string) => get<RemediationAction[]>(`/ai-systems/${id}/actions`),
    createAction: (id: string, body: Partial<RemediationAction>) => post<RemediationAction>(`/ai-systems/${id}/actions`, body),
    updateAction: (id: string, aid: string, body: Partial<RemediationAction>) => patch<RemediationAction>(`/ai-systems/${id}/actions/${aid}`, body),
    risks: (id: string) => get<Risk[]>(`/ai-systems/${id}/risks`),
    changes: (id: string) => get<{ items: ComplianceDelta[]; snapshots: ComplianceSnapshot[] }>(`/ai-systems/${id}/compliance/changes`),
    createRisk: (id: string, body: Partial<Risk>) => post<Risk>(`/ai-systems/${id}/risks`, body),
    updateRisk: (id: string, rid: string, body: Partial<Risk>) => patch<Risk>(`/ai-systems/${id}/risks/${rid}`, body),
    allActions: (open = false) => get<RemediationAction[]>(`/assessment/actions${open ? '?open=true' : ''}`),
    allRisks: (open = false) => get<Risk[]>(`/assessment/risks${open ? '?open=true' : ''}`),
    updateLifecycleSettings: (body: Partial<LifecycleSettings>) => patch<LifecycleSettings>('/ai-systems/lifecycle/settings', body),
  },
  usage: {
    report: (params: Record<string, string>) =>
      get<UsageReport>(`/usage?${new URLSearchParams(params).toString()}`),
    alerts: (params: Record<string, string>) =>
      get<BudgetAlert[]>(`/usage/alerts?${new URLSearchParams(params).toString()}`),
  },
  dashboard: {
    summary: (days = 7) => get<DashboardSummary>(`/dashboard/summary?days=${days}`),
    timeline: (hours = 24) =>
      get<{ hour: string; total: number; blocked: number; oversight: number }[]>(
        `/dashboard/timeline?hours=${hours}`
      ),
  },
  agents: {
    list: (params?: Record<string, string>) => {
      const q = params ? '?' + new URLSearchParams(params).toString() : '';
      return get<Agent[]>(`/agents${q}`);
    },
    get: (id: string) => get<Agent>(`/agents/${id}`),
    create: (body: unknown) => post<Agent>('/agents', body),
    updateStatus: (id: string, status: AgentStatus) => patch(`/agents/${id}/status`, { status }),
    // Tylko wycofany agent bez historii (API zwraca 409 z wyjaśnieniem)
    delete: (id: string) => del<{ deleted: string; name: string }>(`/agents/${id}`),
    updateRegistry: (id: string, body: unknown) => patch(`/agents/${id}/registry`, body),
    // Przeniesienie kluczy API i reguł funkcji na innego aktywnego agenta (przed wycofaniem)
    transfer: (id: string, targetAgentId: string) =>
      post<AgentTransferResult>(`/agents/${id}/transfer`, { target_agent_id: targetAgentId }),
    piiProfileTemplates: () => get<PiiProfileTemplates>('/agents/pii-profile-templates'),
    compliance: (id: string) => get<ComplianceReport>(`/agents/${id}/compliance`),
    stats: (id: string, days = 30) => get<Record<string, unknown>>(`/agents/${id}/stats?days=${days}`),
  },
  oversight: {
    pending: () => get<OversightTask[]>('/oversight/pending'),
    startReview: (id: string) => post(`/oversight/${id}/start-review`),
    review: (id: string, action: string, comment?: string) =>
      post(`/oversight/${id}/review`, { action, comment }),
    history: (days = 30) => get(`/oversight/history?days=${days}`),
    contentToken: (id: string) =>
      post<{ oversight_id: string; gateway_id: string; expires_at: number; url: string }>(`/oversight/${id}/content-token`),
  },
  audit: {
    list: (params?: Record<string, string>) => {
      const q = params ? '?' + new URLSearchParams(params).toString() : '';
      return get<AuditEntry[]>(`/audit${q}`);
    },
    summary: (days = 7) => get(`/audit/summary?days=${days}`),
    trace: (callId: string) => get<CallTrace>(`/audit/trace/${callId}`),
    traceTask: (taskId: string) => get<CallTrace>(`/audit/trace?task_id=${encodeURIComponent(taskId)}`),
    filters: (params: Record<string, string>) =>
      get<{ features: string[]; pii_categories: string[] }>(`/audit/filters?${new URLSearchParams(params).toString()}`),
  },
  reports: {
    agentPdfUrl: (id: string) => `${API}/agents/${id}/report/pdf`,
  },
  policies: {
    simulate: (body: { agent_id: string; messages: { role: string; content: string }[]; model?: string; overrides?: Record<string, unknown> }) =>
      post<SimulationResult>('/policies/simulate', body),
    testCases: {
      list: (agentId?: string) => get<PolicyTestCase[]>(`/policies/test-cases${agentId ? `?agent_id=${agentId}` : ''}`),
      create: (body: { agent_id: string; name: string; messages: { role: string; content: string }[]; model?: string | null; expected: string; expected_pii?: string[] }) =>
        post<PolicyTestCase>('/policies/test-cases', body),
      delete: (id: string) => del<{ deleted: string }>(`/policies/test-cases/${id}`),
      run: (agentId?: string) => post<TestRunResult>(`/policies/test-cases/run${agentId ? `?agent_id=${agentId}` : ''}`, {}),
    },
    list: () => get<Policy[]>('/policies?active_only=false'),
    toggle: (id: string) => patch<Policy>(`/policies/${id}/toggle`, {}),
    updateKeywords: (id: string, keywords: string[]) =>
      patch<Policy>(`/policies/${id}/keywords`, { keywords }),
    create: (body: unknown) => post<Policy>('/policies', body),
  },
  compliance: {
    list: (riskLevel?: RiskLevel, activeOnly?: boolean) => {
      const params = new URLSearchParams();
      if (riskLevel) params.set('risk_level', riskLevel);
      if (activeOnly) params.set('active_only', 'true');
      const q = params.toString();
      return get<AiActRequirement[]>(`/compliance${q ? `?${q}` : ''}`);
    },
    create: (body: unknown) => post<AiActRequirement>('/compliance', body),
    update: (id: string, body: unknown) => put<AiActRequirement>(`/compliance/${id}`, body),
    delete: (id: string) => del<{ deleted: string }>(`/compliance/${id}`),
  },
  providers: {
    list: (activeOnly = false) => get<Provider[]>(`/providers${activeOnly ? '?active_only=true' : ''}`),
    get: (id: string) => get<Provider>(`/providers/${id}`),
    create: (body: unknown) => post<Provider>('/providers', body),
    update: (id: string, body: unknown) => patch<Provider>(`/providers/${id}`, body),
    delete: (id: string) => del<{ deleted: string; name: string }>(`/providers/${id}`),
    setHealth: (id: string, healthy: boolean) =>
      patch<Provider>(`/providers/${id}/health?healthy=${healthy}`, {}),
    probeSettings: (id: string, body: { health_probe_enabled?: boolean; health_probe_interval_s?: number; auto_health?: boolean }) =>
      patch<Provider>(`/providers/${id}/probe`, body),
    probeNow: (id: string) => post<{ source: string; skipped?: boolean; changed: boolean | null; provider?: Provider }>(`/providers/${id}/probe`, {}),
    healthHistory: (id: string) => get<{ checks: ProviderHealthCheck[]; last_failover_test: (FailoverPlan & { run_at: string; covered: number; uncovered: number; result: FailoverPlan }) | null }>(`/providers/${id}/health-history`),
    failoverTest: (id: string) => post<FailoverPlan>(`/providers/${id}/failover-test`, {}),
  },
  demo: {
    scenarios: () =>
      get<Record<string, Record<string, { label: string; description: string; expected: string }>>>(
        '/demo/scenarios'
      ),
    seedStatus: () =>
      get<{ seeded: boolean; audit_entries: number; oversight_items: number; fleet_agents: number }>('/demo/seed/status'),
    seed: () =>
      post<{ message?: string; seeded_audit_entries?: number }>('/demo/seed'),
    reset: () =>
      del<{ deleted_audit_entries: number; deleted_oversight_entries: number; deleted_fleet_agents: number }>('/demo/seed'),
    seedFleet: () =>
      post<{ message?: string; seeded_agents?: number; high_risk?: number; unacceptable?: number;
             gaps?: { high_risk_bez_nadzoru: number; high_risk_bez_podstawy_prawnej: number; zalegle_przeglady: number } }>('/demo/seed-fleet'),
    resetFleet: () =>
      del<{ deleted_agents: number }>('/demo/seed-fleet'),
    run: (agent_id: string, scenario: string) =>
      post<Record<string, unknown>>('/demo/run', { agent_id, scenario }),
  },
  // 055: profil prawny organizacji (typ podmiotu, instytucja finansowa, wielkość)
  organization: {
    profile: () => get<OrgLegalProfile>('/organization/profile'),
    updateProfile: (body: { entity_type?: EntityType | null; financial_institution?: boolean; org_size?: OrgSize | null }) =>
      patch<OrgLegalProfile>('/organization/profile', body),
  },
  settings: {
    list: () => get<Record<string, Setting[]>>('/settings'),
    update: (key: string, value: unknown) =>
      put<Setting>(`/settings/${encodeURIComponent(key)}`, { value }),
    reload: () => post<{ status: string }>('/settings/reload'),
    history: (key: string) =>
      get<SettingHistoryEntry[]>(`/settings/${encodeURIComponent(key)}/history`),
  },
  // Administracja organizacji (partner / it_admin)
  gateways: {
    list: () => get<Gateway[]>('/gateways'),
    // Token rejestracyjny zwracany TYLKO w tej odpowiedzi (enrollment_token)
    create: (body: { name: string; environment: string }) =>
      post<Gateway & { enrollment_token: string; enrollment_expires_at: string }>('/gateways', body),
    renewToken: (id: string) =>
      post<{ gateway_id: string; enrollment_token: string; enrollment_expires_at: string }>(`/gateways/${id}/enrollment-token`),
    revoke: (id: string) => post<Gateway>(`/gateways/${id}/revoke`),
    update: (id: string, body: { content_url: string | null }) => patch<Gateway>(`/gateways/${id}`, body),
    commands: (id: string) => get<GatewayCommand[]>(`/gateways/${id}/commands`),
    sendCommand: (id: string, command: GatewayCommandName, params: Record<string, string> = {}) =>
      post<GatewayCommand>(`/gateways/${id}/commands`, { command, params }),
    bundlePreview: () => get<SignedBundle>('/gateways/bundle/preview'),
  },
  users: {
    list: () => get<OrgUser[]>('/auth/users'),
    // Bez hasła — API generuje tymczasowe (temporary_password, pokazywane raz)
    create: (body: { email: string; full_name: string; role: UserRole }) =>
      post<OrgUser & { temporary_password?: string }>('/auth/users', body),
    update: (id: string, body: { role?: UserRole; status?: UserStatus; full_name?: string }) =>
      patch<OrgUser>(`/auth/users/${id}`, body),
    // Hasło tymczasowe generuje przeglądarka; API ustawia must_change_password
    setPassword: (id: string, newPassword: string) =>
      post<{ message: string; temporary_password?: string }>(`/auth/users/${id}/password`, { new_password: newPassword }),
  },
  apiKeys: {
    list: () => get<ApiKey[]>('/auth/api-keys'),
    create: (body: { name: string; agent_id: string | null; expires_days: number | null;
                     attribution?: { client?: string; feature?: string } | null; pilot?: boolean }) =>
      post<ApiKeyCreated>('/auth/api-keys', body),
    revoke: (id: string) => del<{ message: string }>(`/auth/api-keys/${id}`),
  },
  // Panel super-admina platformy
  workspace: {
    list: () => get<{ available: WorkspaceKind[] }>('/workspace'),
    get: (kind: WorkspaceKind) => get<Workspace>(`/workspace/${kind}`),
    snapshots: {
      list: (kind: WorkspaceKind) => get<{ items: Snapshot[]; can_create: boolean }>(`/workspace/${kind}/snapshots`),
      create: (kind: WorkspaceKind, body: { title?: string; period_days?: number }) => post<Snapshot>(`/workspace/${kind}/snapshots`, body),
      get: (kind: WorkspaceKind, id: string) => get<Snapshot>(`/workspace/${kind}/snapshots/${id}`),
    },
  },
  integrations: {
    eventTypes: () => get<{ schema: string; wildcard: string; severities: IntegrationSeverity[]; types: IntegrationEventType[] }>('/integrations/event-types'),
    overview: () => get<IntegrationsOverview>('/integrations/overview'),
    webhooks: () => get<WebhookEndpoint[]>('/integrations/webhooks'),
    createWebhook: (body: WebhookInput) => post<WebhookEndpoint>('/integrations/webhooks', body),
    updateWebhook: (id: string, body: Partial<WebhookInput> & { enabled?: boolean }) => put<WebhookEndpoint>(`/integrations/webhooks/${id}`, body),
    deleteWebhook: (id: string) => del<{ deleted: boolean }>(`/integrations/webhooks/${id}`),
    testWebhook: (id: string) => post<{ ok: boolean; status_code: number | null; error: string | null; delivery_id: string }>(`/integrations/webhooks/${id}/test`),
    rotateSecret: (id: string) => post<WebhookEndpoint>(`/integrations/webhooks/${id}/rotate-secret`),
    deliveries: (id: string, limit = 50) => get<WebhookDelivery[]>(`/integrations/webhooks/${id}/deliveries?limit=${limit}`),
    retryDelivery: (id: string, deliveryId: string) => post<{ queued: boolean }>(`/integrations/webhooks/${id}/deliveries/${deliveryId}/retry`),
    sentinel: () => get<{ connector: SentinelConnector | null; defaults: Record<string, string> }>('/integrations/sentinel'),
    saveSentinel: (body: SentinelInput) => put<{ connector: SentinelConnector }>('/integrations/sentinel', body),
    testSentinel: () => post<{ ok: boolean; error?: string }>('/integrations/sentinel/test'),
    disableSentinel: () => post<{ connector: SentinelConnector }>('/integrations/sentinel/disable'),
  },
  sso: {
    get: () => get<SsoSettings>('/sso'),
    save: (body: SsoConfigInput) => put<SsoSettings>('/sso', body),
    remove: () => del<{ deleted: boolean }>('/sso'),
    test: () => post<{ ok: boolean; error?: string; issuer?: string; keys?: number }>('/sso/test'),
    addDomain: (domain: string) => post<SsoDomain>('/sso/domains', { domain }),
    removeDomain: (id: string) => del<{ deleted: boolean }>(`/sso/domains/${id}`),
    verifyDomain: (id: string) => post<{ verified: boolean; txt_name?: string; txt_value?: string }>(`/sso/domains/${id}/verify`),
    setExempt: (userId: string, exempt: boolean) => put<{ user_id: string; exempt: boolean }>(`/sso/exempt/${userId}`, { exempt }),
    events: (limit = 100) => get<AuthEvent[]>(`/sso/events?limit=${limit}`),
  },
  mfa: {
    enroll: () => post<{ secret: string; otpauth_uri: string }>('/auth/mfa/enroll'),
    verify: (code: string) => post<{ mfa_enabled: boolean; recovery_codes: string[] }>('/auth/mfa/verify', { code }),
    disable: (password: string, code: string) => post<{ mfa_enabled: boolean }>('/auth/mfa/disable', { password, code }),
    recoveryCodes: (code: string) => post<{ recovery_codes: string[] }>('/auth/mfa/recovery-codes', { code }),
  },
  platform: {
    tenants: () => get<PlatformTenant[]>('/platform/tenants'),
    createTenant: (body: {
      slug: string; name: string; default_locale?: string;
      admin_email: string; admin_full_name: string;
    }) => post<TenantCreated>('/platform/tenants', body),
    updateTenant: (id: string, body: { name?: string; status?: TenantStatus; profile?: TenantProfile; is_demo?: boolean; jurisdictions?: string[];
                                   entity_type?: EntityType | null; financial_institution?: boolean; org_size?: OrgSize | null }) =>
      patch<PlatformTenant>(`/platform/tenants/${id}`, body),
    deleteTenant: (id: string) => del<unknown>(`/platform/tenants/${id}`),
    seedBankDemo: (id: string) => post<BankDemoSeeded>(`/platform/tenants/${id}/demo/bank`),
    resetBankDemo: (id: string) => del<{ agents: number; systems: number; users: number }>(`/platform/tenants/${id}/demo/bank`),
    tenantUsers: (id: string) => get<TenantUser[]>(`/platform/tenants/${id}/users`),
    resetMfa: (id: string, userId: string) => post<{ mfa_enabled: boolean }>(`/platform/tenants/${id}/users/${userId}/mfa/reset`),
    tenantSso: (id: string) => get<{ sso: PlatformSsoStatus | null; domains: SsoDomain[] }>(`/platform/tenants/${id}/sso`),
    verifyTenantDomain: (id: string, domainId: string) =>
      post<{ verified: boolean; domain: string }>(`/platform/tenants/${id}/sso/domains/${domainId}/verify`),
    resetPassword: (id: string, userId: string) =>
      post<{ temporary_password: string }>(`/platform/tenants/${id}/users/${userId}/reset-password`),
    enter: (id: string) => post<{ access_token: string }>(`/platform/tenants/${id}/enter`),
    audit: (limit = 200) => get<PlatformAuditEntry[]>(`/platform/audit?limit=${limit}`),
    catalog: {
      releases: (jurisdiction?: string) => get<CatalogRelease[]>(`/platform/catalog/releases${jurisdiction ? `?jurisdiction=${jurisdiction}` : ''}`),
      release: (id: string) => get<CatalogRelease & { items: CatalogItem[] }>(`/platform/catalog/releases/${id}`),
      createRelease: (body: { jurisdiction: string; version: string; title: string; notes?: string; effective_from?: string; source_ids?: string[]; prepared_by?: string }) =>
        post<CatalogRelease>('/platform/catalog/releases', body),
      updateRelease: (id: string, body: { title?: string; notes?: string; effective_from?: string; source_ids?: string[]; prepared_by?: string; status?: 'draft' | 'in_review' }) =>
        patch<CatalogRelease>(`/platform/catalog/releases/${id}`, body),
      publish: (id: string, reviewed_by: string) => post<CatalogRelease & { moved_obligations: number; revalidation: number }>(`/platform/catalog/releases/${id}/publish`, { reviewed_by }),
      addItem: (id: string, body: CatalogItemBody) => post<CatalogItem>(`/platform/catalog/releases/${id}/items`, body),
      updateItem: (id: string, itemId: string, body: Partial<CatalogItemBody>) => patch<CatalogItem>(`/platform/catalog/releases/${id}/items/${itemId}`, body),
      deleteItem: (id: string, itemId: string) => del<unknown>(`/platform/catalog/releases/${id}/items/${itemId}`),
      sources: () => get<LegalSource[]>('/platform/catalog/sources'),
      createSource: (body: Record<string, unknown>) => post<LegalSource>('/platform/catalog/sources', body),
      updateSource: (id: string, body: Record<string, unknown>) => patch<LegalSource>(`/platform/catalog/sources/${id}`, body),
      documents: (sourceId: string) => get<LegalDocument[]>(`/platform/catalog/sources/${sourceId}/documents`),
      rollouts: (releaseId: string) => get<ReleaseRollout[]>(`/platform/catalog/releases/${releaseId}/rollouts`),
      retryRollout: (releaseId: string, tenantId: string) => post<{ ok: boolean }>(`/platform/catalog/releases/${releaseId}/rollouts/${tenantId}/retry`, {}),
      runRollouts: () => post<{ applied: number; announced: number; failed: number; emails: number; remapped?: number }>('/platform/catalog/rollouts/run', {}),
      extract: (sourceId: string, docId: string, body: { release_id: string; base_release_id?: string }) =>
        post<CatalogExtraction & { items: CatalogExtractionItem[] }>(`/platform/catalog/sources/${sourceId}/documents/${docId}/extract`, body),
      extractions: (releaseId: string) => get<CatalogExtraction[]>(`/platform/catalog/releases/${releaseId}/extractions`),
      extraction: (id: string) => get<CatalogExtraction & { items: CatalogExtractionItem[] }>(`/platform/catalog/extractions/${id}`),
      reviewExtractionItem: (extractionId: string, itemId: string, body: Record<string, unknown>) =>
        post<CatalogExtractionItem>(`/platform/catalog/extractions/${extractionId}/items/${itemId}/review`, body),
    },
  },
};

// ── Administracja organizacji ─────────────────────────────────────────────────

export const USER_ROLES = ['partner', 'it_admin', 'compliance_officer', 'associate', 'reviewer'] as const;
export type UserRole = (typeof USER_ROLES)[number];
export const USER_STATUSES = ['active', 'suspended', 'pending'] as const;
export type UserStatus = (typeof USER_STATUSES)[number];

export interface OrgUser {
  id: string;
  email: string;
  full_name: string;
  role: UserRole;
  status: UserStatus;
  department?: string | null;
  phone?: string | null;
  last_login_at: string | null;
  created_at?: string;
}

export interface ApiKey {
  id: string;
  name: string;
  key_prefix: string;
  agent_id: string | null;
  agent_name: string | null;
  expires_at: string | null;
  last_used_at: string | null;
  active: boolean;
  created_at: string;
  // Etykiety klucza do audytu bez nagłówków X-GovAI-* (E8.2)
  attribution?: { client?: string; feature?: string };
  // Klucz pilotażowy (034): przyjmowany przez system AI na etapie „pilot”
  pilot?: boolean;
}

export interface ApiKeyCreated {
  id: string;
  name: string;
  key_prefix: string;
  key: string;             // surowy klucz — tylko w tej odpowiedzi
  agent_id: string | null;
  expires_at: string | null;
}

// ── Platforma (super-admin) ───────────────────────────────────────────────────

export type TenantStatus = 'active' | 'suspended';

export type TenantProfile = 'law_firm' | 'bank' | 'enterprise';
export type EntityType = 'public_authority' | 'body_governed_by_public_law' | 'union_body' | 'private_public_service' | 'private';
export type OrgSize = 'sme' | 'small_mid_cap' | 'large';
export interface OrgLegalProfile {
  id: string; slug: string; name: string; profile: TenantProfile; jurisdictions: string[];
  entity_type: EntityType | null; financial_institution: boolean; org_size: OrgSize | null;
}

export interface PlatformTenant {
  id: string;
  slug: string;
  name: string;
  status: TenantStatus;
  is_demo: boolean;
  profile: TenantProfile;
  jurisdictions: string[];
  entity_type: EntityType | null;          // 055: profil prawny organizacji
  financial_institution: boolean;
  org_size: OrgSize | null;
  demo_dataset: 'law_firm' | 'bank' | null;
  created_at: string;
  deleted_at: string | null;
  users_count: number;
  agents_count: number;
  sso?: PlatformSsoStatus | null;
}

export interface TenantCreated {
  tenant: PlatformTenant;
  admin: { id: string; email: string };
  temporary_password: string;
}

export interface TenantUser {
  id: string;
  email: string;
  full_name: string;
  role: UserRole;
  status: UserStatus;
  last_login_at: string | null;
  mfa_enabled?: boolean;
  sso_exempt?: boolean;
  is_super_admin?: boolean;
}

// SSO i MFA (048)
export interface PlatformSsoStatus { provider_kind: SsoProviderKind; display_name: string; enabled: boolean; enforce: boolean; domains: number; verified: number }
export type SsoProviderKind = 'entra' | 'oidc';
export interface SsoDomain {
  id: string; domain: string; verified: boolean; verified_at: string | null; verified_by: string | null;
  txt_name?: string; txt_value?: string;
}
export interface SsoConfig {
  provider_kind: SsoProviderKind; display_name: string; entra_tenant_id: string | null; issuer: string; client_id: string;
  scopes: string; email_claim: string; name_claim: string; groups_claim: string | null; group_role_map: Record<string, string>;
  default_role: string; enabled: boolean; enforce: boolean; jit_provisioning: boolean; has_client_secret: boolean;
  last_test_at: string | null; last_test_ok: boolean | null; last_test_error: string | null;
}
export interface SsoSettings {
  config: SsoConfig | null;
  domains: SsoDomain[];
  exempt_users: { id: string; email: string; full_name: string; status: string }[];
  redirect_uri: string | null;
}
export interface SsoConfigInput {
  provider_kind: SsoProviderKind; display_name: string; entra_tenant_id?: string | null; issuer?: string | null;
  client_id: string; client_secret?: string | null; scopes?: string; email_claim?: string; name_claim?: string;
  groups_claim?: string | null; group_role_map?: Record<string, string>; default_role: string;
  enabled: boolean; enforce: boolean; jit_provisioning: boolean;
}
export interface AuthEvent {
  id: string; user_id: string | null; email: string | null; method: string; result: 'ok' | 'failed';
  reason: string | null; ip_address: string | null; created_at: string;
}

export interface PlatformAuditEntry {
  id?: string | number;
  time: string;
  actor_user_id: string | null;
  actor_email: string;
  action: string;
  tenant_id: string | null;
  tenant_slug?: string | null;
  tenant_name?: string | null;
  details: Record<string, unknown> | null;
}

/** Hasło tymczasowe generowane w przeglądarce (reset przez admina organizacji). */
export function generateTemporaryPassword(length = 16): string {
  // Bez znaków mylących (0/O, 1/l/I) — hasło bywa przepisywane ręcznie
  const alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';
  const bytes = new Uint32Array(length);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, b => alphabet[b % alphabet.length]).join('');
}

export type SettingType = 'number' | 'int' | 'bool' | 'string' | 'json';

export interface Setting {
  key: string;
  value: unknown;
  value_type: SettingType;
  category: string;
  label: string;
  description: string | null;
  unit: string | null;
  min_value: number | null;
  max_value: number | null;
  editable: boolean;
  updated_by: string | null;
  updated_at: string;
  // Multitenancy: false = parametr platformy (zmienia tylko super-admin);
  // overridden = organizacja nadpisała wartość domyślną (default_value)
  tenant_editable?: boolean;
  overridden?: boolean;
  default_value?: unknown;
}

export interface SettingHistoryEntry {
  id: number;
  key: string;
  old_value: unknown;
  new_value: unknown;
  updated_by: string | null;
  updated_at: string;
}
