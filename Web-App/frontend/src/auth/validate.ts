/**
 * The account form's rules. They match the API's (api/auth.py), so a form that passes here is
 * not rejected there; the API still checks everything itself.
 */
export const USERNAME_PATTERN = /^[A-Za-z0-9_.-]{3,20}$/;
export const PASSWORD_MIN_LENGTH = 8;
/** bcrypt only reads the first 72 bytes of a password. */
export const PASSWORD_MAX_BYTES = 72;
export const FULL_NAME_MAX_LENGTH = 100;

export const USERNAME_HINT = "3 to 20 letters, numbers, dots, dashes or underscores.";
export const PASSWORD_HINT = `At least ${PASSWORD_MIN_LENGTH} characters.`;

export interface RegisterForm {
  username: string;
  fullName: string;
  password: string;
  confirm: string;
}

export type RegisterErrors = Partial<Record<keyof RegisterForm, string>>;

export function validateRegister(form: RegisterForm): RegisterErrors {
  const errors: RegisterErrors = {};
  const username = form.username.trim();
  if (!username) errors.username = "Enter a username.";
  else if (!USERNAME_PATTERN.test(username)) errors.username = `Usernames are ${USERNAME_HINT.toLowerCase()}`;

  if (form.fullName.trim().length > FULL_NAME_MAX_LENGTH) {
    errors.fullName = `Use at most ${FULL_NAME_MAX_LENGTH} characters.`;
  }

  if (!form.password) errors.password = "Enter a password.";
  else if (form.password.length < PASSWORD_MIN_LENGTH) errors.password = `Use at least ${PASSWORD_MIN_LENGTH} characters.`;
  else if (new TextEncoder().encode(form.password).length > PASSWORD_MAX_BYTES) {
    errors.password = "That password is too long. Use a shorter one.";
  }

  if (!errors.password && form.confirm !== form.password) errors.confirm = "The passwords don't match.";
  return errors;
}
