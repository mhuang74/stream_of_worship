package org.streamofworship.android.feature.auth

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import org.streamofworship.android.R
import org.streamofworship.android.core.config.AppConfig
import org.streamofworship.android.core.design.SowColors
import org.streamofworship.android.core.design.SowDims
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowLoadingState
import org.streamofworship.android.core.design.SowPageHead
import org.streamofworship.android.core.design.SowPrimaryButton
import org.streamofworship.android.core.design.SowType
import org.streamofworship.android.core.network.AuthApi
import org.streamofworship.android.core.network.NetworkAvailability
import org.streamofworship.android.core.network.SowApiClientFactory
import org.streamofworship.android.core.network.displayText
import org.streamofworship.android.core.session.AndroidOfflineAccountStore
import org.streamofworship.android.core.session.AndroidSecureSessionCookieStore
import org.streamofworship.android.core.session.AuthController
import org.streamofworship.android.core.session.AuthRepository
import org.streamofworship.android.core.session.AuthSessionManager
import org.streamofworship.android.core.session.AuthState

@Composable
fun rememberAuthController(
    config: AppConfig = AppConfig.fromBuildConfig(),
    context: Context = LocalContext.current.applicationContext,
): AuthController {
    return viewModel(key = config.normalizedApiBaseUrl) { AuthViewModel(config, context) }.controller
}

private class AuthViewModel(config: AppConfig, context: Context) : ViewModel() {
    private val cookieStore = AndroidSecureSessionCookieStore(context)
    private val apiClient = SowApiClientFactory.create(config = config, cookieStore = cookieStore)
    val controller =
        AuthSessionManager(
            repository = AuthRepository(apiClient.create<AuthApi>(), cookieStore),
            scope = viewModelScope,
            offlineAccount = AndroidOfflineAccountStore(context, config.normalizedApiBaseUrl),
            hasNetwork = NetworkAvailability(context)::isAvailable,
        )

    init {
        controller.restoreSession()
    }
}

@Composable
fun AuthenticatedAppGate(
    authController: AuthController = rememberAuthController(),
    offlineContent: @Composable (String) -> Unit = {},
    restoreOnEntry: Boolean = true,
    protectedContent: @Composable () -> Unit,
) {
    val authState by authController.authState.collectAsState()
    var mode by remember { mutableStateOf(AuthScreenMode.Login) }

    LaunchedEffect(authController) {
        if (restoreOnEntry) authController.restoreSession()
    }

    when (val state = authState) {
        AuthState.Restoring ->
            SowLoadingState(
                label = stringResource(R.string.auth_restoring_session),
                body = stringResource(R.string.auth_restoring_body),
                modifier =
                    Modifier
                        .fillMaxSize()
                        .padding(24.dp),
            )

        AuthState.Unauthenticated ->
            if (mode == AuthScreenMode.Login) {
                LoginScreen(
                    loading = false,
                    formError = null,
                    onSubmit = authController::signIn,
                    onRegisterClick = { mode = AuthScreenMode.Register },
                )
            } else {
                RegisterScreen(
                    loading = false,
                    formError = null,
                    onSubmit = authController::register,
                    onLoginClick = { mode = AuthScreenMode.Login },
                )
            }

        is AuthState.Error ->
            // Any auth failure (401, server, network, malformed) routes the user back to
            // the form so transient backend/network errors during sign-in/up do not strand
            // them on a generic restore-session error banner.
            if (mode == AuthScreenMode.Login) {
                LoginScreen(
                    loading = false,
                    formError = state.error.displayText(),
                    onSubmit = authController::signIn,
                    onRegisterClick = { mode = AuthScreenMode.Register },
                )
            } else {
                RegisterScreen(
                    loading = false,
                    formError = state.error.displayText(),
                    onSubmit = authController::register,
                    onLoginClick = { mode = AuthScreenMode.Login },
                )
            }

        is AuthState.Authenticated -> protectedContent()
        is AuthState.Offline -> offlineContent(state.accountId)
    }
}

@Composable
fun LoginScreen(
    loading: Boolean,
    formError: String?,
    onSubmit: (email: String, password: String) -> Unit,
    onRegisterClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var errors by remember { mutableStateOf(LoginValidationErrors()) }

    AuthFormScaffold(
        title = stringResource(R.string.auth_sign_in_title),
        subtitle = stringResource(R.string.auth_sign_in_subtitle),
        modifier = modifier.testTag("login-screen"),
    ) {
        OutlinedTextField(
            value = email,
            onValueChange = {
                email = it
                errors = errors.copy(email = null)
            },
            label = { Text(stringResource(R.string.auth_email)) },
            isError = errors.email != null,
            supportingText = { errors.email?.let { Text(stringResource(it)) } },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = password,
            onValueChange = {
                password = it
                errors = errors.copy(password = null)
            },
            label = { Text(stringResource(R.string.auth_password)) },
            isError = errors.password != null,
            supportingText = { errors.password?.let { Text(stringResource(it)) } },
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        FormError(formError)
        SowPrimaryButton(
            text =
                if (loading) {
                    stringResource(R.string.auth_signing_in)
                } else {
                    stringResource(R.string.auth_sign_in)
                },
            onClick = {
                val nextErrors = AuthValidation.validateLogin(email = email, password = password)
                errors = nextErrors
                if (nextErrors.isValid) {
                    onSubmit(email.trim(), password)
                }
            },
            enabled = !loading,
            block = true,
        )
        SowGhostButton(
            text = stringResource(R.string.auth_create_account),
            onClick = onRegisterClick,
            enabled = !loading,
            block = true,
        )
    }
}

@Composable
fun RegisterScreen(
    loading: Boolean,
    formError: String?,
    onSubmit: (name: String, email: String, password: String) -> Unit,
    onLoginClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var name by remember { mutableStateOf("") }
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var confirmPassword by remember { mutableStateOf("") }
    var errors by remember { mutableStateOf(RegisterValidationErrors()) }

    AuthFormScaffold(
        title = stringResource(R.string.auth_register_title),
        subtitle = stringResource(R.string.auth_register_subtitle),
        modifier = modifier.testTag("register-screen"),
    ) {
        OutlinedTextField(
            value = name,
            onValueChange = {
                name = it
                errors = errors.copy(name = null)
            },
            label = { Text(stringResource(R.string.auth_name)) },
            isError = errors.name != null,
            supportingText = { errors.name?.let { Text(stringResource(it)) } },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = email,
            onValueChange = {
                email = it
                errors = errors.copy(email = null)
            },
            label = { Text(stringResource(R.string.auth_email)) },
            isError = errors.email != null,
            supportingText = { errors.email?.let { Text(stringResource(it)) } },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        PasswordField(
            value = password,
            label = stringResource(R.string.auth_password),
            error = errors.password,
            onValueChange = {
                password = it
                errors = errors.copy(password = null)
            },
        )
        PasswordField(
            value = confirmPassword,
            label = stringResource(R.string.auth_confirm_password),
            error = errors.confirmPassword,
            onValueChange = {
                confirmPassword = it
                errors = errors.copy(confirmPassword = null)
            },
        )
        FormError(formError)
        SowPrimaryButton(
            text =
                if (loading) {
                    stringResource(R.string.auth_creating_account)
                } else {
                    stringResource(R.string.auth_create_account)
                },
            onClick = {
                val nextErrors =
                    AuthValidation.validateRegister(
                        name = name,
                        email = email,
                        password = password,
                        confirmPassword = confirmPassword,
                    )
                errors = nextErrors
                if (nextErrors.isValid) {
                    onSubmit(name.trim(), email.trim(), password)
                }
            },
            enabled = !loading,
            block = true,
        )
        SowGhostButton(
            text = stringResource(R.string.auth_sign_in),
            onClick = onLoginClick,
            enabled = !loading,
            block = true,
        )
    }
}

@Composable
private fun FormError(formError: String?) {
    formError?.let {
        Text(
            text = it,
            color = SowColors.Bad,
            style = SowType.Meta,
            modifier = Modifier.testTag("auth-form-error"),
        )
    }
}

@Composable
private fun PasswordField(
    value: String,
    label: String,
    error: Int?,
    onValueChange: (String) -> Unit,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        label = { Text(label) },
        isError = error != null,
        supportingText = { error?.let { Text(stringResource(it)) } },
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
        singleLine = true,
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
private fun AuthFormScaffold(
    title: String,
    subtitle: String,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(PaddingValues(vertical = SowDims.Space16)),
    ) {
        SowPageHead(title = title, subtitle = subtitle)
        Column(
            modifier = Modifier.padding(horizontal = SowDims.Space16),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            content()
        }
    }
}

private enum class AuthScreenMode {
    Login,
    Register,
}
