export const DEFAULT_SETTINGS_SECTIONS = {
  logo: true,
  business: true,
  account: false,
  address: false,
  invoiceDefaults: false,
  taxSettings: false,
  paymentMethods: false,
  clientLinks: false,
  smtpSettings: false,
  mcpIntegration: false,
  botApi: false,
  backup: false
};

export function createProfileForm() {
  return {
    name: '',
    businessName: '',
    email: '',
    phone: '',
    addressLine1: '',
    addressLine2: '',
    city: '',
    state: '',
    postalCode: '',
    country: 'United States',
    ein: '',
    accentColor: '#16a34a',
    defaultPaymentTermsDays: 30,
    defaultCurrencyCode: 'USD',
    defaultNotes: '',
    defaultPaymentInstructions: '',
    defaultTaxEnabled: false,
    defaultTaxRate: '',
    defaultTaxName: 'Tax',
    clientLinksEnabled: false
  };
}

export function createSmtpForm() {
  return {
    enabled: false,
    host: '',
    port: 587,
    username: '',
    password: '',
    fromEmail: '',
    fromName: '',
    useTls: true,
    passwordSet: false
  };
}

export function createBackupForm() {
  return {
    enabled: true,
    retentionDays: 30,
    s3Enabled: false,
    s3EndpointUrl: '',
    s3AccessKeyId: '',
    s3SecretAccessKey: '',
    s3Bucket: '',
    s3Region: '',
    s3Prefix: 'invoice-machine-backups'
  };
}

export function createApiAccessState() {
  return {
    appBaseUrl: ''
  };
}

export function createPaymentMethodDraft() {
  return {
    name: '',
    instructions: ''
  };
}

export function mapProfileToProfileForm(profile) {
  return {
    name: profile.name || '',
    businessName: profile.business_name || '',
    email: profile.email || '',
    phone: profile.phone || '',
    addressLine1: profile.address_line1 || '',
    addressLine2: profile.address_line2 || '',
    city: profile.city || '',
    state: profile.state || '',
    postalCode: profile.postal_code || '',
    country: profile.country || 'United States',
    ein: profile.ein || '',
    accentColor: profile.accent_color || '#16a34a',
    defaultPaymentTermsDays: profile.default_payment_terms_days ?? 30,
    defaultCurrencyCode: profile.default_currency_code || 'USD',
    defaultNotes: profile.default_notes || '',
    defaultPaymentInstructions: profile.default_payment_instructions || '',
    defaultTaxEnabled: profile.default_tax_enabled || false,
    // Number() drops padding: 10.00 shows as 10.
    defaultTaxRate: `${Number(profile.default_tax_rate) || ''}`,
    defaultTaxName: profile.default_tax_name || 'Tax',
    clientLinksEnabled: profile.client_links_enabled || false
  };
}

export function mapSmtpSettingsToForm(settings) {
  return {
    enabled: settings.smtp_enabled || false,
    host: settings.smtp_host || '',
    port: settings.smtp_port || 587,
    username: settings.smtp_username || '',
    password: '',
    fromEmail: settings.smtp_from_email || '',
    fromName: settings.smtp_from_name || '',
    useTls: settings.smtp_use_tls !== false,
    passwordSet: settings.smtp_password_set || false
  };
}

export function mapBackupSettingsToForm(settings) {
  return {
    enabled: settings.backup_enabled,
    retentionDays: settings.backup_retention_days,
    s3Enabled: settings.backup_s3_enabled,
    s3EndpointUrl: settings.backup_s3_endpoint_url || '',
    s3AccessKeyId: '',
    s3SecretAccessKey: '',
    s3Bucket: settings.backup_s3_bucket || '',
    s3Region: settings.backup_s3_region || '',
    s3Prefix: settings.backup_s3_prefix || 'invoice-machine-backups'
  };
}

export function mapProfileToApiAccess(profile) {
  return {
    appBaseUrl: profile.app_base_url || ''
  };
}

export function buildProfilePayload(form, paymentMethods, appBaseUrl) {
  return {
    name: form.name || undefined,
    business_name: form.businessName || null,
    email: form.email || null,
    phone: form.phone || null,
    address_line1: form.addressLine1 || null,
    address_line2: form.addressLine2 || null,
    city: form.city || null,
    state: form.state || null,
    postal_code: form.postalCode || null,
    country: form.country || undefined,
    ein: form.ein || null,
    accent_color: form.accentColor || undefined,
    default_payment_terms_days:
      form.defaultPaymentTermsDays == null || form.defaultPaymentTermsDays === ''
        ? undefined
        : Number(form.defaultPaymentTermsDays),
    default_currency_code: form.defaultCurrencyCode || undefined,
    default_notes: form.defaultNotes || null,
    default_payment_instructions: form.defaultPaymentInstructions || null,
    payment_methods: paymentMethods,
    app_base_url: appBaseUrl || null,
    default_tax_enabled: form.defaultTaxEnabled,
    // The rate cannot be null, so an emptied field means no tax.
    default_tax_rate: form.defaultTaxRate || 0,
    default_tax_name: form.defaultTaxName || undefined,
    client_links_enabled: form.clientLinksEnabled
  };
}

/**
 * The server refuses a changed username unless the password is sent again, and a
 * password without a username is never used, so clearing one clears both.
 */
export function removesSmtpPassword(form) {
  return form.passwordSet && !form.username && !form.password;
}

export function buildSmtpPayload(form) {
  const data = {
    smtp_enabled: form.enabled,
    // null clears a field; one left out would silently keep its old value.
    smtp_host: form.host || null,
    smtp_port: Number(form.port) || 587,
    smtp_username: form.username || null,
    smtp_from_email: form.fromEmail || null,
    smtp_from_name: form.fromName || null,
    smtp_use_tls: form.useTls
  };
  if (form.password) {
    data.smtp_password = form.password;
  } else if (removesSmtpPassword(form)) {
    data.smtp_password = null;
  }
  return data;
}

export function buildBackupPayload(form) {
  const data = {
    backup_enabled: form.enabled,
    backup_retention_days: Number(form.retentionDays) || 30,
    backup_s3_enabled: form.s3Enabled
  };

  if (form.s3Enabled) {
    data.backup_s3_endpoint_url = form.s3EndpointUrl || null;
    data.backup_s3_bucket = form.s3Bucket || null;
    data.backup_s3_region = form.s3Region || null;
    data.backup_s3_prefix = form.s3Prefix || null;
    if (form.s3AccessKeyId && !form.s3AccessKeyId.includes('*')) {
      data.backup_s3_access_key_id = form.s3AccessKeyId;
    }
    if (form.s3SecretAccessKey && !form.s3SecretAccessKey.includes('*')) {
      data.backup_s3_secret_access_key = form.s3SecretAccessKey;
    }
  }

  return data;
}

export function formatBackupBytes(bytes) {
  if (bytes === 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

export function formatBackupDate(isoString) {
  return new Date(isoString).toLocaleString();
}

// Backups run nightly, so a day plus a couple of hours' slack means one was missed.
const STALE_BACKUP_MS = 26 * 60 * 60 * 1000;

function formatAge(ms) {
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return 'just now';
  const [count, unit] =
    minutes < 60
      ? [minutes, 'minute']
      : minutes < 48 * 60
        ? [Math.floor(minutes / 60), 'hour']
        : [Math.floor(minutes / (24 * 60)), 'day'];
  return `${count} ${unit}${count === 1 ? '' : 's'} ago`;
}

/** The newest backup's age, and whether automatic backups have fallen behind. */
export function describeLastBackup(backups, enabled, now = Date.now()) {
  // A pre-restore copy holds the data that was replaced; it is not a backup of this data.
  const times = backups.filter((b) => !b.pre_restore).map((b) => new Date(b.created_at).getTime());
  if (times.length === 0) {
    return { label: enabled ? 'No backup yet' : 'No backups. Automatic backups are off', stale: enabled };
  }
  const age = Math.max(0, now - Math.max(...times));
  return { label: `Last backup: ${formatAge(age)}`, stale: enabled && age > STALE_BACKUP_MS };
}
