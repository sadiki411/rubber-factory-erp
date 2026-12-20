export type MoldStatus = 'IN_STOCK' | 'ON_MACHINE' | 'OUTSOURCED'

export interface User {
  id: number
  username: string
  display_name?: string
  read_only?: boolean
  dispatch_only?: boolean
  dispatch_readonly?: boolean
  can_manage_business?: boolean
}

export type InventoryQualityStatus = 'WAITING' | 'PASSED' | 'FAILED' | 'HOLD'
export type InventoryContainerType = 'BAG' | 'BASKET'

export interface InventoryProduct {
  id: number
  product_code: string
  product_name: string
  specification: string
  material: string
  unit_weight_g?: string | number | null
  latest_quality_unit_weight_g?: string | number | null
  effective_unit_weight_g?: string | number | null
  product_specification?: number | null
  is_active: boolean
  notes?: string
}

export interface InventoryContainer {
  id: number
  container_code: string
  container_type: InventoryContainerType
  location?: number | null
  location_code?: string | null
  bag_count: number
  pieces_per_bag?: number | null
  quantity: number
  status: 'ACTIVE' | 'EMPTY' | 'CLOSED'
  batch: {
    id: number
    batch_no: string
    quality_status: InventoryQualityStatus
    received_on: string
    source_note?: string
    customer_only?: string
    product: InventoryProduct
    inspector?: number | null
    inspected_on?: string | null
  }
}

export interface InventoryLocation {
  id: number
  code: string
  rack_code: string
  rack_type: 'LARGE' | 'SMALL' | 'FRIDGE'
  level_no?: number | null
  position_no?: number | null
  label: string
  is_active: boolean
  allows_basket: boolean
  allows_bag: boolean
  allows_multiple_containers?: boolean
  containers?: NonNullable<InventoryLocation['container']>[]
  container?: {
    id: number
    container_code: string
    container_type: InventoryContainerType
    batch_no: string
    product_id: number
    product_name: string
    product_code: string
    specification: string
    material: string
    quantity: number
    quality_status: InventoryQualityStatus
    bag_count: number
    pieces_per_bag?: number | null
    inspector_name?: string
    inspector_id?: number | null
    inspected_on?: string | null
    received_on?: string
    unit_weight_g?: string | number | null
    updated_at?: string
    source_return_no?: string
    customer_only?: string
  } | null
}

export interface InventoryTopUp {
  id: number
  transaction_id: number
  received_on: string
  quality_status: InventoryQualityStatus
  inspector_id?: number | null
  inspector_name: string
  inspected_on?: string | null
  product_snapshot: { id: number; product_code: string; product_name: string; specification: string; material: string }
  quantity: number
  quantity_before: number
  quantity_after: number
  bag_count_before: number
  bag_count_after: number
  notes: string
  created_by_name: string
  created_at: string
}

export interface InventorySummary {
  failed_quantity?: number
  held_quantity?: number
  total_quantity: number
  available_quantity: number
  waiting_inspection_quantity: number
  active_containers: number
  occupied_locations: number
  location_count: number
}

export interface PublicInventoryLocation {
  id: number
  code: string
  label: string
  is_active: boolean
  containers?: NonNullable<PublicInventoryLocation['container']>[]
  container: {
    container_code: string
    container_type_label: string
    batch_no: string
    product_code: string
    product_name: string
    specification: string
    material: string
    quantity: number
    quality_status_label: string
    bag_count: number
    pieces_per_bag: number | null
  } | null
}

export interface PublicLocationHistoryEntry {
  id: number
  created_at: string
  operation_label: string
  item_code: string
  item_name: string
  specification: string
  material?: string
  batch_no?: string
  container_code?: string
  quantity_change?: number | null
  from_location: string | null
  to_location: string | null
  from_machine?: string | null
  to_machine?: string | null
}

export interface InventoryAvailability {
  total_quantity: number
  available_quantity: number
  waiting_inspection_quantity: number
  locations: Array<{
    location: string
    container_code: string
    quantity: number
    quality_status: InventoryQualityStatus
    batch_no: string
  }>
}

export interface MaterialRemainder {
  id: number
  material: string
  weight_kg: string | number
  remaining_weight_kg: string | number
  stored_on: string
  fridge_code: string
  note?: string
  created_by_name?: string
  created_at?: string
  updated_at?: string
}

export interface MaterialRemainderUse {
  id: number
  remainder: number
  weight_kg: string | number
  note?: string
  created_at?: string
}

export interface SessionResponse {
  authenticated: boolean
  user?: User
}

export interface MoldModel {
  id: number
  code: string
  name?: string
  product_name: string
  description?: string
  active?: boolean
  is_active?: boolean
}

export interface Machine {
  id: number
  code: string
  name: string
  active?: boolean
  is_active?: boolean
  note?: string
  current_mold_count?: number
}

export interface Processor {
  id: number
  code: string
  name: string
  active?: boolean
  is_active?: boolean
  contact?: string
  phone?: string
  note?: string
}

export interface RackSummary {
  id: number
  code: string
  name: string
  configured?: boolean
  is_configured?: boolean
  locked?: boolean
  structure_locked?: boolean
  level_count?: number
  occupied_count?: number
  active_slot_count?: number
}

export interface RackSlot {
  id: number
  code?: string
  rack_id?: number
  rack_code?: string
  level_no?: number
  zone_id?: number
  zone_code?: string
  zone_label?: string
  display_code: string
  position_no: number
  stack_level: number
  active: boolean
  is_enabled?: boolean
  available?: boolean
  capacity_mode?: number
  is_blocked?: boolean
  blocking_reason?: string
  mold?: Pick<MoldAsset, 'id' | 'asset_code' | 'status'> & {
    model_code?: string
    product_name?: string
    status_label?: string
  }
  occupied?: boolean
  occupant?: {
    id: number
    asset_code: string
    model_code?: string
    product_name?: string
    status?: MoldStatus
    status_label?: string
  } | null
}

export interface RackZone {
  id: number
  code: string
  name: string
  current_capacity: number
  allowed_capacities: number[]
  stack_levels: number
  supports_stacking: boolean
  stacking_enabled: boolean
  is_active: boolean
  blocking_reason?: string
  slots: RackSlot[]
}

export interface RackLevel {
  id: number
  level_no: number
  label?: string
  zones: RackZone[]
}

export interface RackLayout {
  rack: RackSummary
  levels: RackLevel[]
}

export interface SlotLocation {
  id: number
  display_code: string
  rack_code?: string
  level_no?: number
  zone_name?: string
  position_no?: number
  stack_level?: number
}

export interface MoldAsset {
  cavity_summary?: { mapped: boolean; open: number; dead: number; total: number | null; effective: number | null } | null
  id: number
  asset_code: string
  code?: string
  mold_model: MoldModel
  model?: MoldModel
  status: MoldStatus
  status_display?: string
  slot?: SlotLocation | null
  machine?: Machine | null
  processor?: Processor | null
  status_changed_at?: string
  image?: string | null
  main_image?: string | null
  note?: string
  notes?: string
  can_stack?: boolean
  allows_stacking?: boolean
  default_cavities?: number | null
  created_at?: string
  updated_at?: string
}

export interface MoldMovement {
  id: number
  action: 'PUTAWAY' | 'MOVE' | 'LOAD_MACHINE' | 'SEND_OUT' | string
  action_display?: string
  from_status?: MoldStatus | null
  to_status: MoldStatus
  from_location?: string | null
  to_location?: string | null
  note?: string
  operator_name?: string
  created_at: string
}

export interface ApiList<T> {
  count?: number
  next?: string | null
  previous?: string | null
  results: T[]
}

export interface ImportIssue {
  level: 'error' | 'warning'
  sheet?: string
  row?: number
  field?: string
  stage?: string
  recorded_at?: string
  message: string
}

export interface ImportPreviewRow {
  row_no: number
  row_key: string
  asset_code: string
  model_code: string
  product_name?: string
  status: MoldStatus
  location?: string
  valid?: boolean
}

export interface ImportPreview {
  token: string
  file_name: string
  source_type?: 'standard' | 'legacy'
  total_rows: number
  valid_rows: number
  error_count: number
  warning_count: number
  rows: ImportPreviewRow[]
  issues: ImportIssue[]
}

export type OrderStatus = 'OPEN' | 'COMPLETED' | 'CANCELLED'
export type OrderMaterialStatus = 'UNKNOWN' | 'NOT_RECEIVED' | 'PARTIAL' | 'SUFFICIENT' | 'OVER'
export type OrderProcessCardStatus = 'NOT_RECEIVED' | 'PARTIAL' | 'RECEIVED'

export interface ProductSpecification {
  id: number
  product_name: string
  default_inspection_mode?: 'UNSET' | 'MANUAL' | 'MACHINE'
  pieces_per_pack?: number | null
  customer_product_no?: string
  specification?: string
  material?: string
  material_length?: string
  cut_weight?: string
  actual_material_length?: string
  actual_cut_weight?: string
  large_strip_weight_g?: number | string | null
  large_strip_count?: number | null
  small_strip_weight_g?: number | string | null
  small_strip_count?: number | null
  forming_material_weight_g?: number | string | null
  image?: string | null
  strip_count?: string
  primary_curing?: string
  secondary_curing?: string
  total_cavities?: string
  effective_cavities?: string
  mold_in_stock?: string
  mold_model?: MoldModel | null
  mold_model_id?: number | null
  mold_no?: string
  mold_size?: string
  notes?: string
  normalized_key?: string
  is_active: boolean
  source_sheet?: string
  source_row?: number | null
  source_key?: string
  raw_data?: Record<string, unknown>
  latest_unit_weight_g?: number | string | null
  latest_unit_weight_measured_on?: string | null
  unit_weight_history_count?: number
  created_at?: string
  updated_at?: string
}

export interface Order {
  id: number
  order_no: string
  item_no?: string
  customer_code?: string
  batch_no: string
  product_code: string
  product_name: string
  specification: string
  material: string
  order_quantity: number
  order_date: string | null
  due_date?: string | null
  mold_size?: string
  status: OrderStatus
  status_display?: string
  status_change_reason?: string
  product_specification?: ProductSpecification | null
  /** Latest finished-piece unit weight returned by shipment candidates. */
  unit_weight_g?: number | string | null
  product_specification_id?: number | null
  forming_hours?: number | string | null
  production_required?: boolean | null
  legacy_shipment_text?: string
  required_material_kg?: number | string | null
  manual_received_material_kg?: number | string | null
  imported_received_material_kg?: number | string | null
  received_material_kg?: number | string | null
  material_gap_kg?: number | string | null
  material_status?: OrderMaterialStatus
  process_card_count?: number | null
  process_card_covered_quantity?: number | null
  process_card_status?: OrderProcessCardStatus
  process_card_text?: string
  production_quantity?: string
  produced_quantity?: number
  production_remaining_quantity?: number
  production_requirement_status?: 'NOT_REQUIRED' | 'DELIVERY_COMPLETE' | 'CANCELLED' | 'PRODUCTION_COMPLETE' | 'REQUIRED' | 'UNRECORDED'
  production_target_reached?: boolean
  production_run_count?: number
  final_yield?: OrderFinalYield | null
  inventory_total_quantity?: number
  inventory_available_quantity?: number
  inventory_waiting_inspection_quantity?: number
  shipment_date?: string
  shipped_quantity?: string
  weighted_shipped_quantity?: number
  weighted_remaining_quantity?: number
  shipment_status?: 'UNSHIPPED' | 'PARTIAL' | 'SHIPPED' | 'CANCELLED' | string
  remaining_quantity?: number | string | null
  last_data_updated_at?: string | null
  notes?: string
  source_sheet?: string
  source_row?: number | null
  source_key?: string
  raw_data?: Record<string, unknown>
  created_by_name?: string
  created_at?: string
  updated_at?: string
}

export interface OrderFinalYield {
  group_key: string
  source_token: string
  order_ids: number[]
  run_ids: number[]
  orders: Pick<Order, 'id' | 'order_no' | 'item_no' | 'status' | 'specification' | 'material'>[]
  combined: boolean
  status: 'READY' | 'NO_PRODUCTION' | 'GROUP_INCOMPLETE' | 'PRODUCTION_INCOMPLETE' | 'SOURCE_MISMATCH'
  production_quantity: number
  effective_shipped_quantity: number
  remaining_quantity: number
  remaining_recorded: boolean
  saved_remaining_quantity: number | null
  scope_changed: boolean
  source_changed: boolean
  yield_percent: string | null
  over_100: boolean
  notes: string
  confirmed_at: string | null
  confirmed_by_name: string | null
}

export interface OrderStatusChange {
  id: number
  from_status: OrderStatus | ''
  to_status: OrderStatus
  source: 'MANUAL' | 'SHIPMENT' | 'CUSTOMER_RETURN' | 'IMPORT' | 'SYSTEM' | string
  source_display?: string
  reason: string
  operator_name?: string
  created_at: string
}

export type QualityOrder = Order

export interface MaterialReceipt {
  id: number
  order?: Pick<Order, 'id' | 'order_no' | 'item_no' | 'specification' | 'material' | 'order_quantity'> | null
  order_id?: number | null
  order_no: string
  item_no?: string
  finished_product_name?: string
  specification?: string
  material?: string
  batch_no?: string
  sheet_size?: string
  weight_kg: number | string
  issued_on?: string | null
  manufactured_on?: string | null
  source_sheet?: string
  source_row?: number | null
  source_key?: string
  raw_data?: Record<string, unknown>
  created_at?: string
  updated_at?: string
}

export type BusinessImportRecordType = 'PRODUCT_SPECIFICATION' | 'ORDER' | 'MATERIAL_RECEIPT' | 'INSPECTION_CRITERION' | string

export interface BusinessImportCounts {
  product_specifications: number
  orders: number
  material_receipts: number
  inspection_criteria: number
}

export interface BusinessImportProductCandidate {
  id: number
  product_name: string
  specification: string
  material: string
  mold_no: string
}

export interface BusinessImportPreviewRow {
  row_key: string
  record_type: BusinessImportRecordType
  sheet?: string
  row?: number
  action?: 'CREATE' | 'UPDATE' | 'SKIP' | string
  order_no?: string
  item_no?: string
  specification?: string
  material?: string
  customer_code?: string
  inspection_item?: string
  inspection_lower?: string
  inspection_upper?: string
  inspection_unit?: string
  summary?: string
  changes?: Record<string, { from?: unknown; to?: unknown }>
  product_candidates?: BusinessImportProductCandidate[]
  valid?: boolean
  [key: string]: unknown
}

export interface CutLengthCheckRow {
  row_key: string
  sheet: string
  row: number
  order_no: string
  item_no: string
  specification: string
  material: string
  product_id: number | null
  customer_length: string
  actual_length: string
  customer_mm: string | null
  actual_mm: string | null
  difference_mm: string | null
  status: 'IN_TOLERANCE' | 'SHORTER' | 'LONGER' | 'MISSING_ACTUAL' | 'UNREADABLE_ACTUAL' | 'MISSING_CUSTOMER' | 'UNREADABLE_CUSTOMER' | 'AMBIGUOUS_PRODUCT'
  message: string
  candidates: { id: number; specification: string; material: string; actual_material_length: string }[]
}

export interface CutLengthCheck {
  version: number
  tolerance_mm: string
  rows: CutLengthCheckRow[]
  alert_count: number
  digest: string
}

export interface CutLengthConfirmation {
  digest: string
  user_id: number
  username: string
  confirmed_at: string
  meaning: string
}

export interface BusinessImportPreview {
  token: string
  source_type?: string
  total_rows: number
  counts: BusinessImportCounts
  error_count: number
  warning_count: number
  rows: BusinessImportPreviewRow[]
  issues: ImportIssue[]
  cut_length_check?: CutLengthCheck | null
  mold_check?: ImportMoldCheck | null
}

export interface ImportMoldCheck {
  version: number
  checked_at: string
  alert_count: number
  model_options?: { id: number; code: string; product_name: string; is_active: boolean; in_stock: number; on_machine: number; returned: number }[]
  rows: {
    binding_key: string
    product_id: number | null
    specification: string
    material: string
    customer_mold_no: string
    can_bind: boolean
    orders: { order_no: string; item_no: string; sheet: string; row: number | null }[]
    mold_model_id: number | null
    mold_model_code: string
    selection_source: 'MANUAL' | 'REMEMBERED' | 'CUSTOMER_MATCH' | 'UNLINKED'
    remembered_model_id: number | null
    status: string
    message: string
    needs_attention: boolean
    notices: string[]
    assets: { id: number; asset_code: string; status: string; status_display: string; location: string }[]
  }[]
}

export interface PurchaseImageRow {
  product_specification_id?: number | null
  item_no: string | null
  product_name: string | null
  specification: string | null
  material: string | null
  order_quantity: number | string | null
  unit_price: number | string | null
  amount: number | string | null
  due_date: string | null
}

export interface PurchaseImageDocument {
  document_id: string
  file_name: string
  archive_name?: string
  sha256?: string
  order_no: string | null
  order_date: string | null
  rows: PurchaseImageRow[]
  warnings: string[]
  raw_text: string
}

export interface PurchaseImageRecognition {
  token: string
  customer: '艾斯霖'
  documents: PurchaseImageDocument[]
  requires_human_confirmation: true
}

export interface BusinessImportCommitResult {
  created?: Partial<BusinessImportCounts>
  updated?: Partial<BusinessImportCounts>
  imported?: Partial<BusinessImportCounts>
  skipped?: Partial<BusinessImportCounts>
  counts?: Partial<BusinessImportCounts>
  created_count?: number
  updated_count?: number
  imported_count?: number
  skipped_count?: number
  [key: string]: unknown
}

export interface BusinessImportHistoryActions {
  CREATE: number
  UPDATE: number
  SKIP: number
}

export interface BusinessImportHistorySummary {
  token: string
  original_name: string
  source_type: string
  source_type_display: string
  parser: string
  status: 'PREVIEWED' | 'COMMITTING' | 'COMMITTED' | 'FAILED' | string
  status_display: string
  created_at: string
  committed_at?: string | null
  total_rows: number
  counts: BusinessImportCounts
  actions: BusinessImportHistoryActions
  error_count: number
  warning_count: number
}

export interface BusinessImportHistoryRow extends BusinessImportPreviewRow {
  skip_reason?: string
  skip_reason_code?: string
  reasons: string[]
  issues: ImportIssue[]
}

export interface BusinessImportHistoryDetail extends BusinessImportHistorySummary {
  rows: BusinessImportHistoryRow[]
  issues: ImportIssue[]
  cut_length_check?: CutLengthCheck | null
  cut_length_confirmation?: CutLengthConfirmation | null
  mold_check?: ImportMoldCheck | null
  mold_link_warnings?: string[]
}

export interface RackConfigInput {
  code: string
  name: string
  level_count: number
  zone_type: 'WHOLE' | 'SPLIT'
  allowed_capacities: number[]
  default_capacity: number
  stack_levels: 1 | 2
  default_stacking_enabled: boolean
}

export type ProductionRunStatus = 'PLANNED' | 'RUNNING' | 'PAUSED_ON_MACHINE' | 'PAUSED_UNLOADED' | 'COMPLETED' | 'CANCELLED'
export type ProductionReminderStatus = 'IDLE' | 'MOUNTED' | 'PLANNED' | 'NORMAL' | 'DUE_SOON' | 'OVERDUE'
export type ProductionStationGroup = string
export type ProductionStationPosition = number

export interface ProductionStation {
  id: number
  group: ProductionStationGroup
  position_no: ProductionStationPosition
  code: string
  machine?: Machine | null
  is_active: boolean
}

export interface ProductionDailyLog {
  defective_quantity_recorded?: boolean | null
  defective_quantity_status?: 'RECORDED' | 'UNRECORDED' | 'HISTORICAL_ZERO_UNCONFIRMED'
  id: number
  date: string | null
  operator: string
  operator_employee?: ProductionEmployee | null
  operator_employee_id?: number | null
  operator_pending?: boolean
  assistant_operators?: ProductionEmployee[]
  assistant_operator_ids?: number[]
  shift?: 'DAY' | 'NIGHT' | ''
  sequence_no?: number
  counter_segment?: number
  cumulative_mold_count?: number | null
  produced_mold_count: number
  cavities_snapshot?: number
  defective_quantity?: number
  theoretical_quantity?: number
  qualified_quantity?: number
  is_cancelled?: boolean
  notes?: string
  created_at?: string
  updated_at?: string
}

export interface ProductionEmployee {
  id: number
  employee_no: string
  name: string
  phone?: string
  team?: string
  role?: QualityEmployeeRole
  role_display?: string
  production_enabled?: boolean
  identity_pending?: boolean
  is_active: boolean
  notes?: string
  created_at?: string
  updated_at?: string
}

export interface ProductionEmployeeIdentityMatch {
  id: number
  source_employee_id?: number | null
  source_name: string
  temporary_employee: ProductionEmployee
  candidates: ProductionEmployee[]
  status: 'PENDING' | 'RESOLVED'
  resolved_employee?: ProductionEmployee | null
  resolved_at?: string | null
  resolved_by_name?: string | null
  created_at?: string
  updated_at?: string
}

export interface ProductionRecordAudit {
  id: number
  daily_log?: number | null
  action: string
  before?: Record<string, unknown>
  after?: Record<string, unknown>
  reason?: string
  changed_by_name?: string
  changed_at?: string
}

export interface ProductionMold {
  id: number
  asset_code: string
  model_code: string
  product_name: string
  status: MoldStatus
  default_cavities?: number | null
}

export interface ProductionSettlementInput {
  actual_good_quantity: number
  actual_defective_quantity: number
  total_material_kg: number | string
  labor_cost: number | string
  energy_cost: number | string
  other_cost: number | string
  settlement_notes?: string
}

export interface ProductionRun {
  id: number
  station?: ProductionStation | null
  station_id?: number | null
  order?: Order | null
  order_id?: number | null
  order_allocations?: Array<{
    id: number
    order_id: number
    order_no: string
    item_no?: string
    due_date?: string | null
    planned_quantity: number
    allocated_quantity: number
    remaining_quantity: number
  }>
  final_yield?: ProductionFinalYield | null
  product_specification?: ProductSpecification | null
  product_specification_id?: number | null
  order_no: string
  specification: string
  material: string
  mold?: ProductionMold | null
  mold_id?: number | null
  order_quantity: number
  cavities: number
  estimated_defect_rate: number | string
  estimated_defect_mode?: 'RATE' | 'QUANTITY'
  estimated_defect_quantity?: number
  planned_mold_count: number
  compound_size?: string
  large_strip_weight_g?: number | string | null
  large_strip_count?: number | null
  small_strip_weight_g?: number | string | null
  small_strip_count?: number | null
  strip_weight_kg?: number | string | null
  strips_per_batch?: number | null
  curing_seconds?: number | string
  estimated_hours: number | string
  loaded_at?: string | null
  expected_change_at?: string | null
  material_changed_at?: string | null
  unloaded_at?: string | null
  status: ProductionRunStatus
  status_display?: string
  operator?: string
  unit_price?: number | string
  material_unit_price?: number | string
  notes?: string
  daily_logs?: ProductionDailyLog[]
  produced_mold_count?: number
  actual_good_quantity?: number | null
  actual_defective_quantity?: number | null
  total_material_kg?: number | string | null
  labor_cost?: number | string | null
  energy_cost?: number | string | null
  other_cost?: number | string | null
  is_settled?: boolean
  settled_at?: string | null
  settled_by_name?: string | null
  settlement_notes?: string
  good_quantity?: number | null
  defective_quantity?: number | null
  material_kg?: number | string | null
  forming_material_weight_g?: number | string | null
  actual_hours?: number | string | null
  progress_percent?: number | string
  remaining_mold_count?: number
  target_reached?: boolean
  theoretical_quantity?: number
  recorded_defective_quantity?: number
  qualified_production_quantity?: number
  overproduction_quantity?: number
  order_production_quantity?: number
  order_remaining_quantity?: number
  order_overproduction_quantity?: number
  order_production_completed?: boolean
  is_ledger_only?: boolean
  segment_no?: number
  counter_segment?: number
  paused_at?: string | null
  pause_note?: string
  continuation_of?: number | null
  order_item_no?: string
  order_product_name?: string
  revenue?: number | string
  total_cost?: number | string
  profit?: number | string
  hourly_efficiency?: number | string | null
  created_by_name?: string
  created_at?: string
  updated_at?: string
}

export interface ProductionFinalYield {
  id?: number | null
  run_id: number
  source_order_ids: number[]
  production_quantity: number
  effective_shipped_quantity: number
  remaining_quantity: number
  yield_percent?: number | string | null
  notes?: string
  confirmed_by_name?: string | null
  confirmed_at?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface ProductionBoardRun {
  id: number
  order_no: string
  station_id: number
  station_code: string
  mold_id?: number | null
  mold_code?: string | null
  mold_model_code?: string | null
  mold_product_name?: string | null
  specification: string
  material: string
  order_quantity: number
  planned_mold_count: number
  produced_mold_count: number
  good_quantity?: number
  progress_percent: number | string
  remaining_mold_count: number
  operator?: string
  status: ProductionRunStatus
  loaded_at?: string | null
  expected_change_at?: string | null
  material_changed_at?: string | null
  estimated_hours: number | string
}

export interface ProductionBoardStation extends ProductionStation {
  run?: ProductionBoardRun | null
  mounted_molds: ProductionMold[]
  reminder_status: ProductionReminderStatus
  minutes_to_change?: number | null
}

export interface ProductionBoardGroup {
  group: ProductionStationGroup
  stations: ProductionBoardStation[]
}

export interface ProductionSummary {
  production_record_count?: number
  period?: { date_from?: string; date_to?: string }
  run_count: number
  completed_run_count: number
  planned_quantity: number
  produced_mold_count: number
  good_quantity?: number
  defective_quantity?: number
  material_kg?: number | string
  actual_hours?: number | string
  revenue?: number | string
  total_cost?: number | string
  profit?: number | string
  average_progress_percent?: number | string
  average_hourly_efficiency?: number | string
  status_counts?: Record<ProductionRunStatus, number>
}

export interface ProductionMonthlyPerformanceOperator {
  employee_id?: number | null
  employee_no?: string
  operator: string
  total_mold_count: number
  production_days: number
  participated_run_count: number
  average_daily_mold_count: number | string
  production_hours: number | string
}

export interface ProductionMonthlyPerformance {
  month: string
  operators: ProductionMonthlyPerformanceOperator[]
  totals: {
    operator_count: number
    total_mold_count: number
    production_days: number
    operator_day_count?: number
    participated_run_count: number
    production_hours: number | string
  }
}

export interface ProductionBoard {
  generated_at: string
  reminder_window_minutes: number
  counts: {
    total: number
    idle: number
    occupied: number
    mounted: number
    planned: number
    running: number
    normal: number
    due_soon: number
    overdue: number
  }
  groups: ProductionBoardGroup[]
}

export interface ProductionImportIssue {
  level: 'error' | 'warning'
  sheet?: string
  row?: number
  field?: string
  message: string
}

export interface ProductionImportPreviewRow {
  row_key: string
  sheet: string
  order_no: string
  station_code?: string
  mold_code?: string
  status?: ProductionRunStatus
  specification?: string
  material?: string
  order_quantity?: number
  cavities?: number
  planned_mold_count?: number
  estimated_hours?: number | string | null
  loaded_at?: string | null
  expected_change_at?: string | null
  unloaded_at?: string | null
  daily_log_count?: number
  is_settled?: boolean
  actual_good_quantity?: number | null
  actual_defective_quantity?: number | null
  total_material_kg?: number | string | null
  labor_cost?: number | string | null
  energy_cost?: number | string | null
  other_cost?: number | string | null
  settlement_notes?: string
  valid?: boolean
  [key: string]: unknown
}

export interface ProductionImportPreview {
  token: string
  source_type: 'order_cards'
  sheet_count: number
  total_rows: number
  daily_log_count?: number
  error_count: number
  warning_count: number
  rows: ProductionImportPreviewRow[]
  issues: ProductionImportIssue[]
}

export type QualityEmployeeRole = 'PRODUCTION' | 'INSPECTOR' | 'REWORKER' | 'BOTH'
export type QualityOrderStatus = OrderStatus
export type ReturnReworkStatus = 'PENDING' | 'PROCESSING' | 'COMPLETED'
export type ReturnReasonCategory = 'APPEARANCE' | 'STICKING' | 'DIMENSION' | 'MATERIAL' | 'MIXED' | 'PACKAGING' | 'OTHER'

export interface QualityEmployee {
  id: number
  employee_no: string
  name: string
  phone?: string
  team?: string
  role: QualityEmployeeRole
  role_display?: string
  production_enabled?: boolean
  work_start_time?: string | null
  work_end_time?: string | null
  lunch_start_time?: string | null
  lunch_end_time?: string | null
  is_active: boolean
  notes?: string
}

export interface QualityShipment {
  id: number
  shipment_no: string
  shipment_date: string
  order: QualityOrder
  order_id?: number
  product_specification_id?: number | null
  product_name?: string
  product_name_snapshot?: string
  customer?: string
  delivery_info?: string
  backfill_reason?: string
  inspector: QualityEmployee
  inspector_id?: number
  /** Weighted shipments may be assigned to more than one inspector. */
  inspectors?: QualityEmployee[]
  inspector_ids?: number[]
  /** Snapshots are used when the shipment was entered without an order link. */
  specification_snapshot?: string
  material_snapshot?: string
  specification?: string
  material?: string
  unit_weight_g?: number | string | null
  unit_weight_g_snapshot?: number | string | null
  total_net_weight_kg?: number | string | null
  single_batch_net_weight_kg?: number | string | null
  net_weight_kg?: number | string | null
  product_batch_count?: number | null
  batch_count?: number | null
  pieces_per_batch?: number | null
  process_card_shipment_quantity?: number | null
  piece_quantity?: number | null
  inspection_quantity: number
  qualified_quantity: number
  defective_quantity: number
  shipped_quantity: number
  rework_count: number
  returned_quantity: number
  notes?: string
}

export interface ReturnRework {
  id: number
  shipment: QualityShipment
  shipment_id?: number
  rework_date: string
  reason_category: ReturnReasonCategory
  reason_category_display?: string
  reason: string
  responsible_inspector: QualityEmployee
  responsible_inspector_id?: number
  rework_employee: QualityEmployee
  rework_employee_id?: number
  returned_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  status: ReturnReworkStatus
  status_display?: string
  work_hours: number | string
  notes?: string
}

/**
 *一期流程卡/批量出货契约。
 *
 * These shapes are additive.  Older deployments do not expose these routes;
 * the quality page falls back to the existing order/shipment endpoints until
 * the backend migration is installed.
 */
export type QualityProcessCardStatus = 'OPEN' | 'PARTIAL_SHIPPED' | 'SHIPPED' | 'CANCELLED' | 'READY' | 'PARTIAL' | 'REWORK' | 'REPLACED'

export interface QualityProcessCardBinding {
  allocation_error?: string | null
  order_allocations?: Array<{ order_id: number; order_no: string; item_no: string; piece_quantity: number; net_weight_kg: string | number }>
  id?: number | string
  process_card_id?: number | string
  card_no?: string
  shipment_batch_id: number | string
  shipment_line_id?: number | string | null
  shipment_unit_no: number
  order_id?: number | null
  shipment_no?: string
  shipment_date?: string | null
  order_no?: string
  item_no?: string
  product_name?: string
  specification?: string
  material?: string
  inspectors?: QualityEmployeeSummary[]
  piece_quantity?: number | null
  net_weight_kg?: number | string | null
}

export interface QualityUnitWeight {
  id: number | string
  product_specification_id?: number | null
  product_specification?: ProductSpecification | null
  mold_model_id?: number | null
  mold_model?: MoldModel | null
  unit_weight_g: number | string | null
  sample_count?: number | null
  sample_total_weight_g?: number | string | null
  measured_on?: string | null
  is_active?: boolean
  notes?: string
}

export interface QualityProcessCard {
  id: string | number
  card_no: string
  order_id: number
  order?: QualityOrder
  source_item_no?: string
  source_order_no?: string
  quantity: number
  unit_weight_g?: number | string | null
  theoretical_weight_kg?: number | string | null
  max_allowed_weight_kg?: number | string | null
  shipped_net_weight_kg?: number | string | null
  delivered_net_weight_kg?: number | string | null
  remaining_weight_kg?: number | string | null
  expected_weight_kg?: number | string | null // legacy alias
  shipped_quantity?: number // optional piece-based summary
  returned_piece_quantity?: number
  delivered_piece_quantity?: number
  shipped_weight_kg?: number | string | null // legacy alias
  due_date?: string | null
  demand_date?: string | null
  received_on?: string | null
  material_issue_weight_kg?: number | string | null
  material_weight_g?: number | string | null // legacy UI alias
  product_code_snapshot?: string
  formula_code_snapshot?: string
  product_name_snapshot?: string
  specification_snapshot?: string
  material_snapshot?: string
  customer_snapshot?: string
  department_snapshot?: string
  special_requirements?: string
  qr_text?: string
  original_image?: string | null
  backfill_reason?: string
  reprint_count?: number
  replaced_by_id?: number | string | null
  replaced_by?: QualityProcessCard | null
  replaces_id?: number | string | null
  replaces?: QualityProcessCard | null
  is_active_card?: boolean
  binding?: QualityProcessCardBinding | null
  unit_binding?: QualityProcessCardBinding | null
  current_return?: QualityReworkCase | null
  tracking_id?: string
  replaces_card_no?: string | null
  replaced_by_card_no?: string | null
  active_card_id?: number | string | null
  active_card_no?: string | null
  unit_weight_config_id?: string | number | null
  sample_count_snapshot?: number | null
  sample_total_weight_g_snapshot?: number | string | null
  measured_on_snapshot?: string | null
  mold_model_code_snapshot?: string
  raw_data?: Record<string, unknown>
  status?: QualityProcessCardStatus
  rework_count?: number
  source?: string
  notes?: string
}

export interface QualityShipmentBatchLineInput {
  /** Existing line identity used only by confirmed-shipment corrections. */
  line_id?: string | number
  process_card_id?: string | number
  /** Printed flow-card number.  Used by confirmed-shipment corrections when
   * the physical card was scanned incorrectly and must be replaced. */
  card_no?: string
  /** Physical package sequence within the shipment. */
  shipment_unit_no?: number
  order_id?: number
  /** Optional snapshots for a manually entered order/specification. */
  order_no?: string
  product_name?: string
  product_name_snapshot?: string
  specification?: string
  material?: string
  specification_snapshot?: string
  material_snapshot?: string
  quantity?: number
  unit_weight_g?: number | null
  unit_weight_g_snapshot?: number | null
  expected_weight_kg?: number | null
  actual_weight_kg?: number
  net_weight_kg?: number
  piece_quantity?: number
  total_net_weight_kg?: number
  single_batch_net_weight_kg?: number
  product_batch_count?: number
  batch_count?: number
  pieces_per_batch?: number
  process_card_shipment_quantity?: number
  tolerance_percent?: number
  notes?: string
}

export interface QualityShipmentBatchInput {
  internal_sources?: import('./flowcards').InternalSource[]
  shipment_no?: string
  shipment_date?: string | null
  order_id?: number | null
  order_ids?: number[]
  order_no?: string
  product_name?: string
  product_specification_id?: number | null
  specification?: string
  material?: string
  specification_snapshot?: string
  material_snapshot?: string
  unit_weight_g?: number | null
  unit_weight_g_snapshot?: number | null
  total_net_weight_kg?: number | null
  /** One scale reading; the server multiplies it by product_batch_count. */
  single_batch_net_weight_kg?: number | null
  net_weight_kg?: number | null
  product_batch_count?: number | null
  batch_count?: number | null
  pieces_per_batch?: number | null
  /** Standard quantity shown on one flow card / repeated weighed batch. */
  process_card_shipment_quantity?: number | null
  piece_quantity?: number | null
  inspector_id?: number | null
  inspector_ids?: number[]
  client_key?: string
  /** Required when the shipment date is earlier than today. */
  backfill_reason?: string
  notes?: string
  /** Required by the confirmed-batch amendment action; ignored for creates. */
  amend_reason?: string
  /** Original physical package numbers deleted by this correction. */
  removed_shipment_units?: number[]
  confirm_warnings?: boolean
  /** Optional card-to-physical-batch links; unscanned repeated batches remain valid. */
  process_card_bindings?: Array<{
    card_no: string
    shipment_unit_no: number
    order_id?: number | null
  }>
  lines: QualityShipmentBatchLineInput[]
}

export interface QualityShipmentBatchResult {
  id?: string | number
  shipment_no?: string
  client_key?: string
  shipment_date?: string | null
  order_id?: number | null
  order?: QualityOrder | null
  order_no?: string
  product_name?: string
  product_name_snapshot?: string
  product_specification_id?: number | null
  product_specification?: ProductSpecification | null
  specification?: string
  material?: string
  specification_snapshot?: string
  material_snapshot?: string
  unit_weight_g?: number | string | null
  unit_weight_g_snapshot?: number | string | null
  total_net_weight_kg?: number | string | null
  single_batch_net_weight_kg?: number | string | null
  net_weight_kg?: number | string | null
  product_batch_count?: number | null
  batch_count?: number | null
  pieces_per_batch?: number | null
  process_card_shipment_quantity?: number | null
  piece_quantity?: number | null
  inspector_id?: number | null
  inspector?: QualityEmployee | null
  inspector_ids?: number[]
  inspectors?: QualityEmployee[]
  line_count?: number
  shipped_quantity?: number
  actual_weight_kg?: number | string
  warnings?: string[]
  status?: 'DRAFT' | 'CONFIRMED' | 'VOID'
  /** Actual order fulfilment written when the batch is confirmed. */
  order_allocations?: QualityShipmentOrderAllocation[]
  /** Physical flow-card bindings returned with a batch detail. */
  process_card_bindings?: QualityProcessCardBinding[]
  card_sources?: QualityShipmentCardSource[]
  /** Optional audit reason returned by amendment/void actions. */
  void_reason?: string
}

/** Stored identity evidence, distinct from fulfilment allocation. */
export interface QualityShipmentCardSource {
  card_id?: string | number | null
  card_no: string
  shipment_unit_no?: number | null
  line_id?: string | number | null
  piece_quantity?: number | null
  net_weight_kg?: string | number | null
  quantity_scope?: 'PHYSICAL_UNIT' | 'LINE' | null
  historical_only?: boolean
  evidence: Array<{ code: string; label: string }>
  current_system_order?: { id: number; order_no: string; item_no: string } | null
  original_paper_order?: null
  paper_order_evidence?: string
}

export interface QualityCardTraceEvent {
  key: string
  type: 'shipment' | 'reshipment' | 'return' | 'correction'
  id: number
  document_no: string
  business_date?: string | null
  occurred_at: string
  status: string
  card_sources?: QualityShipmentCardSource[]
  batch_quantity?: number | null
  quantity_evidence?: string
  scope?: string
  batch_weight_kg?: string
  allocation_scope?: string
  allocations?: Array<{ line_id: number; order_id: number; order_no: string; item_no: string; piece_quantity: number; net_weight_kg: string }>
  piece_quantity?: number
  net_weight_kg?: string | null
  return_round?: number | null
  reason?: string
  operator_id?: number
  before_card_nos?: string[]
  after_card_nos?: string[]
  url: string
}

export interface QualityCardShipmentTrace {
  card_id: string | number
  card_no: string
  cards: Array<{ id: number; card_no: string; status: string }>
  events: QualityCardTraceEvent[]
  shipment_count: number
  return_count: number
  limitations: string[]
}

export interface QualityShipmentBatch extends QualityShipmentBatchResult {
  id: string | number
  shipment_no: string
  status?: 'DRAFT' | 'CONFIRMED' | 'VOID'
  inspector_id?: number | null
  inspector_ids?: number[]
  inspectors?: QualityEmployee[]
  date_pending?: boolean
  customer?: string
  delivery_info?: string
  net_weight_kg?: number | string
  backfill_reason?: string
  notes?: string
  lines?: QualityShipmentBatchLine[]
}

/** Payload accepted by the confirmed-shipment amendment action.  It is kept
 * as a named alias so callers can distinguish an auditable correction from a
 * normal draft create/update while sharing the same line contract. */
export type QualityShipmentBatchAmendInput = QualityShipmentBatchInput

/** One confirmed allocation of a physical shipment line to an order. */
export interface QualityShipmentOrderAllocation {
  id?: string | number
  shipment_line_id?: string | number | null
  order_id: number
  order?: QualityOrder | null
  order_no_snapshot?: string
  item_no_snapshot?: string
  specification_snapshot?: string
  material_snapshot?: string
  piece_quantity: number
  net_weight_kg?: number | string | null
  sequence?: number | null
  is_overflow?: boolean
}

/** Candidate order returned by the weighted shipment entry helper endpoint. */
export interface QualityShipmentCandidate {
  id?: number | string
  order_id?: number | null
  order?: QualityOrder | null
  order_no?: string
  item_no?: string
  product_code?: string
  product_name?: string
  specification?: string
  material?: string
  remaining_quantity?: number | string | null
  remaining_weight_kg?: number | string | null
  unit_weight_g?: number | string | null
  is_candidate?: boolean
  reason?: string
}

/** One server-calculated step in a weighted shipment's order allocation. */
export interface QualityShipmentAllocation {
  order_id: number
  order_no: string
  item_no?: string
  due_date?: string | null
  remaining_before: number
  allocated_quantity: number
  remaining_after: number
  is_source: boolean
  /** True when all matching open orders are full and the source order is intentionally exceeded. */
  is_overflow: boolean
}

/** Read-only preview; confirmation recalculates the same plan transactionally. */
export interface QualityShipmentAllocationPreview {
  source_order_id: number
  requested_quantity: number
  specification: string
  material: string
  allocations: QualityShipmentAllocation[]
  matching_allocated_quantity: number
  overflow_quantity: number
  total_allocated_quantity: number
}

export interface QualityShipmentBatchLine {
  id: string | number
  process_card_id?: string | number
  process_card?: QualityProcessCard
  order_id?: number | null
  order?: QualityOrder | null
  product_specification_id?: number | null
  product_specification?: ProductSpecification | null
  card_no?: string
  unit_weight_g?: number | string | null
  unit_weight_g_snapshot?: number | string | null
  quantity?: number | null
  remaining_quantity?: number | null
  specification_snapshot?: string
  material_snapshot?: string
  net_weight_kg: number | string
  single_batch_net_weight_kg?: number | string | null
  product_batch_count?: number | null
  pieces_per_batch?: number | null
  process_card_shipment_quantity?: number | null
  piece_quantity?: number | null
  theoretical_weight_kg_snapshot?: number | string | null
  max_allowed_weight_kg_snapshot?: number | string | null
  notes?: string
  /** Read-only fulfilment rows returned after confirmation. */
  order_allocations?: QualityShipmentOrderAllocation[]
}

export interface QualityReturnableBatchLineSummary {
  shipment_line_id?: number | string | null
  process_card_id?: number | string | null
  order_id?: number | null
  order_no?: string
  item_no?: string
  card_no?: string
  piece_quantity?: number | null
  net_weight_kg?: number | string | null
}

export type QualityEmployeeSummary = Pick<QualityEmployee, 'id' | 'employee_no' | 'name'> & Partial<Pick<QualityEmployee, 'role' | 'is_active' | 'team'>>

/** One confirmed physical weighed-batch group that can be selected for a whole-batch return. */
export interface QualityReturnableBatch {
  key: string
  source_type: 'WEIGHTED'
  shipment_batch_id: number | string
  shipment_line_id?: number | string | null
  shipment_no: string
  shipment_date?: string | null
  order_ids?: number[]
  order_no?: string
  item_no?: string
  product_name?: string
  specification?: string
  material?: string
  single_batch_net_weight_kg: number | string
  pieces_per_batch: number
  total_batches: number
  available_batches: number
  available_batch_numbers: number[]
  returned_batches: number
  rework_count: number
  next_return_no: number
  inspectors?: QualityEmployeeSummary[]
  lines?: QualityReturnableBatchLineSummary[]
}

export interface QualityReworkSource {
  supplement_kind?: 'REQUEST' | 'REPLACEMENT'
  shipment_batch_id: number | string
  shipment_line_id?: number | string | null
  shipment_unit_no: number
  shipment_no: string
  shipment_date?: string | null
  order_ids?: number[]
  order_no?: string
  item_no?: string
  product_name?: string
  customer?: string
  specification?: string
  material?: string
  single_batch_net_weight_kg: number | string | null
  pieces_per_batch: number | null
  total_batches: number
  inspectors?: QualityEmployeeSummary[]
  lines?: QualityReturnableBatchLineSummary[]
}

export type QualityShipmentLedgerSource = 'LEGACY' | 'WEIGHTED'
export type QualityShipmentLedgerStatus = 'CONFIRMED' | 'DRAFT' | 'VOID'

/** A read-only row from the unified historical and weighted shipment ledger. */
export interface QualityShipmentLedgerRow {
  supplement_kind?: 'REQUEST' | 'REPLACEMENT'
  reused_card_no?: string
  key: string
  source_type: QualityShipmentLedgerSource
  source_id: number | string
  status: QualityShipmentLedgerStatus
  status_display?: string
  shipment_no: string
  shipment_date?: string | null
  order_nos?: string[]
  item_nos?: string[]
  product_names?: string[]
  specifications?: string[]
  materials?: string[]
  due_dates?: string[]
  order_statuses?: string[]
  delivery_statuses?: string[]
  customers?: string[]
  inspectors?: QualityEmployee[]
  inspection_quantity?: number | null
  qualified_quantity?: number | null
  defective_quantity?: number | null
  shipped_quantity?: number | null
  returned_quantity?: number | null
  rework_count?: number | null
  net_weight_kg?: number | string | null
  line_count?: number
  shipment?: QualityShipment | null
  batch?: QualityShipmentBatch | null
  record?: QualityShipment | QualityShipmentBatch | null
}

export type QualityReworkOrigin = 'INTERNAL' | 'CUSTOMER_RETURN'
export type QualityReworkCaseStatus = 'OPEN' | 'PROCESSING' | 'WAITING_REINSPECTION' | 'COMPLETED' | 'WAITING_REWORK' | 'RESHIPPED' | 'SCRAPPED' | 'CANCELLED'

export interface QualityReturnReason {
  id: number | string
  code?: string
  name: string
  label?: string
  is_active?: boolean
}

export interface QualityReworkCase {
  id: number | string
  case_no: string
  origin: QualityReworkOrigin
  process_card_id?: number | string | null
  shipment_batch_id?: number | string | null
  shipment_line_id?: number | string | null
  shipment_unit_no?: number | null
  opened_on: string | null
  backfill_reason?: string
  responsible_inspector_id?: number | null
  inspector_ids?: number[]
  inspectors?: QualityEmployeeSummary[]
  reason_category: ReturnReasonCategory
  reason_category_display?: string
  reason?: string
  affected_quantity?: number | null
  affected_weight_kg?: number | string | null
  status: QualityReworkCaseStatus
  return_round?: number | null
  return_label?: string
  current?: boolean
  is_current_return?: boolean
  date_is_approximate?: boolean
  primary_reason_id?: number | string | null
  primary_reason?: QualityReturnReason | null
  primary_reason_detail?: QualityReturnReason | null
  secondary_reason_ids?: Array<number | string>
  secondary_reasons?: QualityReturnReason[]
  secondary_reason_details?: QualityReturnReason[]
  responsible_inspectors?: QualityEmployeeSummary[]
  process_card_no?: string | null
  active_process_card_no?: string | null
  binding_pending?: boolean
  process_card?: QualityProcessCard | null
  binding?: QualityProcessCardBinding | null
  reshipment?: QualityShipmentBatch | null
  attempt_count?: number
  notes?: string
  attempts?: QualityReworkAttempt[]
  source?: QualityReworkSource | null
}

export interface QualityProcessCardScanResult {
  code?: string
  card_no?: string
  found?: boolean
  binding_required?: boolean
  was_replaced?: boolean
  replacement_notice?: string
  active_card?: QualityProcessCard | null
  scanned_card?: QualityProcessCard | null
  replacements?: QualityProcessCard[]
  replacement_chain?: QualityProcessCard[]
  binding?: QualityProcessCardBinding | null
  current_return?: QualityReworkCase | null
  timeline?: QualityReworkCase[]
}

export interface QualityReworkAttempt {
  id: number | string
  case_id?: number | string
  attempt_no?: number
  attempt_date: string
  backfill_reason?: string
  rework_employee_id?: number | null
  input_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  status: QualityReworkCaseStatus
  input_weight_kg?: number | string
  reworked_weight_kg?: number | string
  recovered_weight_kg?: number | string
  scrap_weight_kg?: number | string
  notes?: string
}

export interface QualityDailyTrend {
  inspection_record_count?: number
  rework_record_count?: number
  date: string
  inspection_quantity: number
  qualified_quantity: number
  defective_quantity: number
  shipped_quantity: number
  returned_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
}

export interface QualityOrderStatistics {
  inspection_record_count?: number
  rework_record_count?: number
  item_no: string
  net_delivered_quantity: number
  remaining_quantity: number
  order_id: number
  order_no: string
  batch_no: string
  product_code: string
  product_name: string
  specification: string
  material: string
  inspection_quantity: number
  qualified_quantity: number
  defective_quantity: number
  shipped_quantity: number
  returned_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  shipment_count: number
  rework_count: number
  first_pass_rate: number | string
  return_rate: number | string
  rework_pass_rate: number | string
}

export interface QualityEmployeeStatistics {
  employee_id: number
  employee_no: string
  name: string
  team?: string
  role: QualityEmployeeRole
  inspection_quantity: number
  qualified_quantity: number
  defective_quantity: number
  shipped_quantity: number
  participated_shipped_quantity: number
  collaborative_shipped_quantity: number
  inspection_record_count: number
  inspection_days: number
  shipment_count: number
  responsible_return_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  first_pass_rate: number | string
  return_rate: number | string
  rework_pass_rate: number | string
}

export interface QualitySummary {
  period: { date_from: string; date_to: string }
  totals: {
    pending_piece_packages?: number
    pending_return_piece_packages?: number
    rework_record_count?: number
    inspection_quantity: number
    qualified_quantity: number
    defective_quantity: number
    shipped_quantity: number
    returned_quantity: number
    reworked_quantity: number
    recovered_quantity: number
    scrap_quantity: number
    shipment_count: number
    inspection_record_count: number
    order_count: number
    first_pass_rate: number | string
    return_rate: number | string | null
    rework_pass_rate: number | string
  }
  shipment_attribution: AnalyticsShipmentAttribution
  daily_trend: QualityDailyTrend[]
  order_stats: QualityOrderStatistics[]
  employee_stats?: QualityEmployeeStatistics[]
}

export type AnalyticsSource = 'AUTOMATIC' | 'MANUAL' | 'COMBINED'
export type ManualPerformanceEntryType = 'PRODUCTION' | 'QUALITY' | 'REWORK'

export interface AnalyticsFinanceMetrics {
  revenue: number | string
  material_cost: number | string
  labor_cost: number | string
  energy_cost: number | string
  other_cost: number | string
  total_cost: number | string
  profit: number | string
  profit_margin?: number | string | null
}

export interface AnalyticsProductionMetrics {
  produced_mold_count: number
  theoretical_output_quantity: number
  automatic_equivalent_hours: number | string
  automatic_actual_machine_hours: number | string
  manual_reported_hours: number | string
  molds_per_equivalent_hour?: number | string | null
  molds_per_reported_hour?: number | string | null
  efficiency_percent?: number | string | null
}

export interface AnalyticsQualityMetrics {
  rework_record_count?: number
  inspection_quantity: number
  qualified_quantity: number
  defective_quantity: number
  shipped_quantity: number
  returned_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  inspection_record_count?: number
  first_pass_rate?: number | string | null
  return_rate?: number | string | null
  rework_pass_rate?: number | string | null
}

export interface AnalyticsDailyTrend extends AnalyticsQualityMetrics, AnalyticsFinanceMetrics {
  production_record_count?: number
  date: string
  automatic_produced_mold_count: number
  manual_produced_mold_count: number
  produced_mold_count: number
  theoretical_output_quantity: number
  automatic_equivalent_hours: number | string
  manual_reported_hours: number | string
  automatic_revenue: number | string
  manual_revenue: number | string
  automatic_total_cost: number | string
  manual_total_cost: number | string
  automatic_profit: number | string
  manual_profit: number | string
}

export interface AnalyticsOperatorPerformance {
  employee_id?: number | null
  employee_no?: string
  operator: string
  automatic_mold_count: number
  primary_mold_count?: number
  assisted_mold_count?: number
  manual_mold_count: number
  total_mold_count: number
  theoretical_output_quantity: number
  automatic_equivalent_hours: number | string
  manual_reported_hours: number | string
  automatic_molds_per_equivalent_hour?: number | string | null
  manual_molds_per_reported_hour?: number | string | null
  average_daily_mold_count?: number | string | null
  production_days: number
  participated_run_count: number
  automatic_record_count: number
  manual_record_count: number
  source: AnalyticsSource
}

export interface AnalyticsStationPerformance extends AnalyticsFinanceMetrics {
  finance_record_count?: number
  actual_machine_time_record_count?: number
  machine_id?: number | null
  machine_code: string
  machine_name: string
  station_id?: number | null
  station_code: string
  group?: string | null
  automatic_mold_count: number
  manual_mold_count: number
  total_mold_count: number
  theoretical_output_quantity: number
  automatic_equivalent_hours: number | string
  automatic_actual_machine_hours: number | string
  manual_reported_hours: number | string
  automatic_molds_per_equivalent_hour?: number | string | null
  manual_molds_per_reported_hour?: number | string | null
  automatic_efficiency_percent?: number | string | null
  run_count: number
  automatic_record_count: number
  manual_record_count: number
  source: AnalyticsSource
}

export interface AnalyticsQualityEmployeePerformance extends AnalyticsQualityMetrics {
  employee_id?: number | null
  employee_no: string
  name: string
  team: string
  role?: QualityEmployeeRole | null
  responsible_return_quantity: number
  participated_shipped_quantity: number
  collaborative_shipped_quantity: number
  inspection_record_count: number
  handled_returned_quantity: number
  rework_hours: number | string
  inspection_days: number
  automatic_record_count: number
  manual_record_count: number
  source: AnalyticsSource
}

export interface AnalyticsDefectReason {
  reason_category: string
  reason_category_display: string
  returned_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  rework_hours: number | string
  share_of_returns?: number | string | null
  rework_pass_rate?: number | string | null
  automatic_record_count: number
  manual_record_count: number
  source: AnalyticsSource
}

export interface AnalyticsOrderPerformance extends AnalyticsQualityMetrics, AnalyticsFinanceMetrics {
  production_record_count?: number
  finance_record_count?: number
  order_quantity?: number | null
  net_delivered_quantity?: number | null
  remaining_quantity?: number | null
  row_key: string
  order_id?: number | null
  order_no: string
  item_no: string
  product_name: string
  specification: string
  material: string
  automatic_produced_mold_count: number
  manual_produced_mold_count: number
  produced_mold_count: number
  theoretical_output_quantity: number
  production_run_count: number
  automatic_record_count: number
  manual_record_count: number
  source: AnalyticsSource
  link_type?: 'ORDER' | 'LEGACY' | string
}

export interface AnalyticsShipmentAttribution {
  factory_shipped_quantity: number
  employee_attributed_quantity: number
  unassigned_employee_quantity: number
  collaborative_unallocated_quantity: number
  other_unattributed_quantity: number
}

export interface AnalyticsQualityWorkRecord {
  rework_case_id?: number
  product_key?: string
  product_code?: string
  product_specification_id?: number | null
  process_cards?: Array<{ id: number; card_no: string; source: string; shipment_unit_no?: number }>
  source_weight_kg?: string | number | null
  weight_basis?: string
  net_weight_kg?: number | string | null
  status?: string
  record_key: string
  business_date: string
  event_type: 'SHIPMENT' | 'RETURN_RESPONSIBILITY' | 'REWORK' | 'MANUAL_QUALITY' | 'MANUAL_REWORK'
  event_type_display: string
  role: 'INSPECTOR' | 'RESPONSIBLE_INSPECTOR' | 'REWORKER'
  product_name: string
  specification: string
  material: string
  order_id?: number | null
  order_no: string
  item_no: string
  process_card_no: string
  source_no: string
  source_type: string
  shipment_batch_id?: number | string | null
  quantity: number
  attributed_quantity: number
  participated_quantity: number
  inspection_quantity?: number | null
  qualified_quantity?: number | null
  defective_quantity?: number | null
  returned_quantity: number
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  return_round?: number | null
  attribution_status: 'ATTRIBUTED' | 'COLLABORATIVE_UNALLOCATED'
}

export interface AnalyticsQualityProductPerformance {
  rework_record_count?: number
  product_key?: string
  product_code?: string
  source_document_count?: number
  product_specification_id?: number | null
  product_name: string
  specification: string
  material: string
  attributed_shipped_quantity: number
  participated_shipped_quantity: number
  responsible_return_quantity: number
  reworked_quantity: number
  record_count: number
}

export interface AnalyticsQualityEmployeeDetail {
  period: { date_from: string; date_to: string }
  employee: Pick<QualityEmployee, 'id' | 'employee_no' | 'name' | 'team' | 'role'>
  product_stats: AnalyticsQualityProductPerformance[]
  records: AnalyticsQualityWorkRecord[]
}

export interface ManualPerformanceEntry {
  id: number
  entry_date: string
  entry_type: ManualPerformanceEntryType
  entry_type_display?: string
  staff_name: string
  order_no?: string
  machine?: Machine | null
  machine_id?: number | null
  quality_employee?: QualityEmployee | null
  quality_employee_id?: number | null
  produced_mold_count: number
  production_hours: number | string
  inspection_quantity: number
  qualified_quantity: number
  defective_quantity: number
  shipped_quantity: number
  returned_quantity: number
  reason_category?: string
  reason_category_display?: string
  reworked_quantity: number
  recovered_quantity: number
  scrap_quantity: number
  rework_hours: number | string
  notes?: string
  created_by_name?: string
  voided_at?: string | null
  voided_by_name?: string | null
  void_reason?: string
  created_at?: string
  updated_at?: string
}

export interface ManualFinancialEntry {
  id: number
  occurred_on: string
  direction: 'INCOME' | 'EXPENSE'
  category: 'SALES' | 'MATERIAL' | 'LABOR' | 'ENERGY' | 'OTHER' | 'ADJUSTMENT'
  direction_display?: string
  category_display?: string
  amount: number | string
  profit_effect?: number | string
  order_no?: string
  machine?: Machine | null
  machine_id?: number | null
  staff_name?: string
  description?: string
  notes?: string
  created_by_name?: string
  voided_at?: string | null
  voided_by_name?: string | null
  void_reason?: string
  created_at?: string
  updated_at?: string
}

export interface AnalyticsDashboard {
  generated_at?: string
  latest_recorded_business_date?: string | null
  latest_production_business_date?: string | null
  freshness_scope?: string
  period: { date_from: string; date_to: string; month?: string | null; group?: string | null; machine_id?: number | null }
  data_basis: {
    production_quantity_date: string
    automatic_production_hours: string
    automatic_actual_machine_hours: string
    manual_production_hours: string
    automatic_finance_date: string
    manual_finance_date: string
    quality_date: string
    rework_date: string
    order_link: string
    quality_filter_scope: string
    employee_shipment_attribution: string
    zero_denominator_rate: null
  }
  sources: Record<string, { automatic: number; manual: number; total: number; [key: string]: number }>
  production: {
    automatic: AnalyticsProductionMetrics
    manual: AnalyticsProductionMetrics
    total: AnalyticsProductionMetrics
    production_days: number
    operator_count: number
    run_count: number
    settled_run_count: number
    unsettled_completed_run_count: number
    status_counts: Record<ProductionRunStatus, number>
    settled_good_quantity: number
    settled_defective_quantity: number
    settled_defect_rate?: number | string | null
  }
  finance?: {
    automatic: AnalyticsFinanceMetrics
    manual: AnalyticsFinanceMetrics
    total: AnalyticsFinanceMetrics
    combined?: AnalyticsFinanceMetrics
  }
  quality: {
    automatic: AnalyticsQualityMetrics
    manual: AnalyticsQualityMetrics
    total: AnalyticsQualityMetrics
    shipment_count: number
    rework_count: number
  }
  quality_attribution: AnalyticsShipmentAttribution
  daily_trend: AnalyticsDailyTrend[]
  operator_performance: AnalyticsOperatorPerformance[]
  station_performance: AnalyticsStationPerformance[]
  quality_employee_performance: AnalyticsQualityEmployeePerformance[]
  defect_reason_breakdown: AnalyticsDefectReason[]
  order_performance: AnalyticsOrderPerformance[]
  manual_entries?: ManualPerformanceEntry[]
  manual_financial_entries?: ManualFinancialEntry[]
}

export const STATUS_META: Record<MoldStatus, { text: string; color: string }> = {
  IN_STOCK: { text: '在库', color: 'success' },
  ON_MACHINE: { text: '上机', color: 'processing' },
  OUTSOURCED: { text: '客户收回', color: 'warning' },
}

export function moldCode(mold: MoldAsset) {
  return mold.asset_code || mold.code || ''
}

export function moldModelOf(mold: MoldAsset) {
  return mold.mold_model || mold.model
}

export function moldLocation(mold: MoldAsset) {
  if (mold.status === 'IN_STOCK') return mold.slot?.display_code || '在库，位置未设置'
  if (mold.status === 'ON_MACHINE') return mold.machine ? `${mold.machine.code} · ${mold.machine.name}` : '上机中'
  return '客户收回'
}
