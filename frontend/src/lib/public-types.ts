export interface VersionedRecord {
  id: number;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface WorkLog extends VersionedRecord {
  original_text: string;
  cleaned_text: string | null;
  category: string | null;
  tags: string[];
  logged_at_utc: string;
  user_local_date: string;
  timezone: string;
  capture_source: string;
}

export interface Note extends VersionedRecord {
  title: string;
  body: string;
  tags: string[];
  pinned: boolean;
  capture_source: string;
}

export interface Reminder extends VersionedRecord {
  title: string;
  description: string | null;
  timezone: string;
  schedule_type: 'once' | 'daily' | 'weekly';
  scheduled_local_time: string | null;
  next_run_at_utc: string | null;
  recurrence_rule: Record<string, unknown> | null;
  enabled: boolean;
}

export interface LedgerEntry extends VersionedRecord {
  direction: 'expense' | 'income';
  amount_minor: number;
  currency: string;
  category: string | null;
  description: string;
  transaction_at_utc: string;
  user_local_date: string;
  timezone: string;
  capture_source: string;
}

export interface LedgerSummary {
  currency: string;
  expense_minor: number;
  income_minor: number;
}

export interface Goal extends VersionedRecord {
  title: string;
  description: string | null;
  target_value: string | null;
  current_value: string;
  unit: string | null;
  start_date: string;
  due_date: string | null;
  status: 'active' | 'paused' | 'completed';
}

export interface NutritionItem extends VersionedRecord {
  nutrition_log_id: number;
  original_item_text: string;
  normalized_name: string;
  quantity_value: string | null;
  quantity_unit: string | null;
  portion_description: string | null;
  estimated_grams: string | null;
  calories: string;
  protein_grams: string;
  carbohydrate_grams: string | null;
  fat_grams: string | null;
  estimation_source: string;
  confidence: string | null;
  visible_assumptions: string[];
  user_modified: boolean;
}

export interface NutritionLog extends VersionedRecord {
  meal_name: string | null;
  logged_at_utc: string;
  user_local_date: string;
  timezone: string;
  original_text: string;
  status: 'draft' | 'confirmed' | 'unestimated';
  total_calories: string;
  total_protein_grams: string;
  total_carbohydrate_grams: string | null;
  total_fat_grams: string | null;
  estimation_source: string;
  overall_confidence: string | null;
  visible_assumptions: string[];
  provider_metadata: Record<string, unknown>;
  clarification_question: string | null;
  confirmed_by_user: boolean;
  user_modified: boolean;
  items: NutritionItem[];
}

export interface NutritionSummary {
  start_date: string;
  end_date: string;
  confirmed_meals: number;
  unestimated_meals: number;
  total_calories: string;
  total_protein_grams: string;
  total_carbohydrate_grams: string | null;
  total_fat_grams: string | null;
  average_daily_calories: string;
  average_daily_protein_grams: string;
  calorie_target: string | null;
  protein_target_grams: string | null;
}

export interface NutritionPreferences {
  owner_id: number;
  version: number;
  timezone: string;
  calorie_target: string | null;
  protein_target_grams: string | null;
  carbohydrate_target_grams: string | null;
  fat_target_grams: string | null;
  default_milk_serving_ml: string;
  measurement_system: 'metric' | 'imperial';
  nutrition_confirmation_required: boolean;
  created_at: string;
  updated_at: string;
}

export interface SchedulePreferences {
  preference_version: number;
  digest_version: number;
  timezone: string;
  sunday_digest_enabled: boolean;
  sunday_digest_time: string;
  next_digest_at_utc: string | null;
}

export type PrivateFactType =
  | 'aadhaar_last4'
  | 'phone'
  | 'bank_account'
  | 'ifsc'
  | 'academic_score'
  | 'other_permitted';

export interface PrivateFact extends VersionedRecord {
  record_uuid: string;
  fact_type: PrivateFactType;
  label: string;
  masked_value: string;
}

export interface RevealedPrivateFact extends PrivateFact {
  value: string;
  notes: string | null;
}

export interface BudgetProgress {
  id: number;
  category: string;
  currency: string;
  limit_minor: number;
  spent_minor: number;
  percent: number;
}

export interface InsightsOverview {
  today: string;
  timezone: string;
  currency: string;
  spending: {
    currency: string;
    daily: Array<{ date: string; amount_minor: number }>;
    month_expense_minor: number;
    month_income_minor: number;
    previous_month_same_period_minor: number;
    month_by_category: Array<{ category: string; amount_minor: number }>;
  };
  activity: {
    streak_days: number;
    active_days_last_30: number;
    work_logs_daily: Array<{ date: string; count: number }>;
    notes_total: number;
  };
  nutrition: {
    today_calories: number | null;
    today_protein_grams: number | null;
    calorie_target: number | null;
    protein_target_grams: number | null;
    daily_calories: Array<{ date: string; calories: number | null }>;
  };
  budgets: BudgetProgress[];
  upcoming_reminders: Array<{
    id: number;
    title: string;
    next_run_at_utc: string;
    schedule_type: string;
  }>;
  goals: Array<{
    id: number;
    title: string;
    current_value: number;
    target_value: number | null;
    unit: string | null;
    due_date: string | null;
    percent: number | null;
  }>;
}

export type ScreenName =
  | 'more'
  | 'home'
  | 'work'
  | 'notes'
  | 'reminders'
  | 'money'
  | 'nutrition'
  | 'vault'
  | 'goals'
  | 'settings'
  | 'export'
  | 'account';
