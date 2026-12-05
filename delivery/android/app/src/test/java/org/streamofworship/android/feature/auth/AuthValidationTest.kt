package org.streamofworship.android.feature.auth

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.streamofworship.android.R

class AuthValidationTest {
    @Test
    fun `login validation requires valid email and eight character password`() {
        val errors = AuthValidation.validateLogin(email = "bad", password = "short")

        assertEquals(R.string.auth_error_email_invalid, errors.email)
        assertEquals(R.string.auth_error_password_short, errors.password)
    }

    @Test
    fun `blank login fields report required resource ids`() {
        val errors = AuthValidation.validateLogin(email = "", password = "")

        assertEquals(R.string.auth_error_email_required, errors.email)
        assertEquals(R.string.auth_error_password_required, errors.password)
    }

    @Test
    fun `register validation requires matching password confirmation`() {
        val errors =
            AuthValidation.validateRegister(
                name = "User",
                email = "user@example.com",
                password = "password123",
                confirmPassword = "different",
            )

        assertEquals(R.string.auth_error_passwords_mismatch, errors.confirmPassword)
    }

    @Test
    fun `register validation requires a name and confirmation`() {
        val errors =
            AuthValidation.validateRegister(
                name = " ",
                email = "user@example.com",
                password = "password123",
                confirmPassword = "",
            )

        assertEquals(R.string.auth_error_name_required, errors.name)
        assertEquals(R.string.auth_error_confirm_required, errors.confirmPassword)
    }

    @Test
    fun `valid register input passes validation`() {
        val errors =
            AuthValidation.validateRegister(
                name = "User",
                email = "user@example.com",
                password = "password123",
                confirmPassword = "password123",
            )

        assertTrue(errors.isValid)
        assertNull(errors.name)
    }
}
