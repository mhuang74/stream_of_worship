package org.streamofworship.android.feature.auth

import androidx.annotation.StringRes
import org.streamofworship.android.R

data class LoginValidationErrors(
    @StringRes val email: Int? = null,
    @StringRes val password: Int? = null,
) {
    val isValid: Boolean = email == null && password == null
}

data class RegisterValidationErrors(
    @StringRes val name: Int? = null,
    @StringRes val email: Int? = null,
    @StringRes val password: Int? = null,
    @StringRes val confirmPassword: Int? = null,
) {
    val isValid: Boolean = name == null && email == null && password == null && confirmPassword == null
}

object AuthValidation {
    private val emailPattern = Regex("^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$")

    fun validateLogin(
        email: String,
        password: String,
    ): LoginValidationErrors =
        LoginValidationErrors(
            email = validateEmail(email),
            password = validatePassword(password),
        )

    fun validateRegister(
        name: String,
        email: String,
        password: String,
        confirmPassword: String,
    ): RegisterValidationErrors =
        RegisterValidationErrors(
            name = if (name.isBlank()) R.string.auth_error_name_required else null,
            email = validateEmail(email),
            password = validatePassword(password),
            confirmPassword =
                when {
                    confirmPassword.isBlank() -> R.string.auth_error_confirm_required
                    confirmPassword != password -> R.string.auth_error_passwords_mismatch
                    else -> null
                },
        )

    private fun validateEmail(email: String): Int? =
        when {
            email.isBlank() -> R.string.auth_error_email_required
            !emailPattern.matches(email) -> R.string.auth_error_email_invalid
            else -> null
        }

    private fun validatePassword(password: String): Int? =
        when {
            password.isBlank() -> R.string.auth_error_password_required
            password.length < 8 -> R.string.auth_error_password_short
            else -> null
        }
}
