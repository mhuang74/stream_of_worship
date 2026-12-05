package org.streamofworship.android.core.design

import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp

object SowColors {
    val Ink = Color(0xFF0B0E13)
    val Surface = Color(0xFF141922)
    val Surface2 = Color(0xFF1B2230)
    val Surface3 = Color(0xFF242D3C)
    val Line = Color(0xFF2C3546)
    val LineSoft = Color(0xFF212A37)
    val Fg = Color(0xFFF1F3F6)
    val Fg2 = Color(0xFFB7C1CE)
    val Fg3 = Color(0xFF909BAA)
    val Cue = Color(0xFFF6B445)
    val CueInk = Color(0xFF1A1205)
    val CueSoft = Cue.copy(alpha = .14f)
    val CueBorder = Cue.copy(alpha = .55f)
    val Ok = Color(0xFF62C48F)
    val Warn = Color(0xFFF0A44A)
    val Bad = Color(0xFFEE8078)
    val OkSoft = Ok.copy(alpha = .12f)
    val WarnSoft = Warn.copy(alpha = .12f)
    val BadSoft = Bad.copy(alpha = .12f)
    val OkBorder = Ok.copy(alpha = .32f)
    val WarnBorder = Warn.copy(alpha = .32f)
    val BadBorder = Bad.copy(alpha = .32f)
}

object SowType {
    private val Sans = FontFamily.SansSerif
    private val Serif = FontFamily.Serif

    val PageTitle = TextStyle(fontFamily = Sans, fontSize = 28.sp, fontWeight = FontWeight.W700)
    val ScreenTitle = TextStyle(fontFamily = Sans, fontSize = 22.sp, fontWeight = FontWeight.W700)
    val PanelTitle = TextStyle(fontFamily = Sans, fontSize = 15.sp, fontWeight = FontWeight.W700)
    val SheetTitle = TextStyle(fontFamily = Sans, fontSize = 18.sp, fontWeight = FontWeight.W700)
    val RowLabel = TextStyle(fontFamily = Sans, fontSize = 16.sp, fontWeight = FontWeight.W600)
    val Body = TextStyle(fontFamily = Sans, fontSize = 15.sp, fontWeight = FontWeight.W400)
    val Meta = TextStyle(fontFamily = Sans, fontSize = 13.sp, fontWeight = FontWeight.W400, color = SowColors.Fg3)
    val Badge = TextStyle(fontFamily = Sans, fontSize = 12.sp, fontWeight = FontWeight.W600)
    val ConsoleName = TextStyle(fontFamily = Sans, fontSize = 13.sp, fontWeight = FontWeight.W600)
    val ConsoleMeta = TextStyle(fontFamily = Sans, fontSize = 12.sp, fontWeight = FontWeight.W600)
    val TimerMain = TextStyle(fontFamily = Sans, fontSize = 13.sp, fontWeight = FontWeight.W600)
    val TimerSub =
        TextStyle(fontFamily = Sans, fontSize = 12.sp, fontWeight = FontWeight.W400, color = SowColors.Fg3.copy(alpha = .82f))
    val TabLabel = TextStyle(fontFamily = Sans, fontSize = 12.sp, fontWeight = FontWeight.W600)
    val SongChipIndex =
        TextStyle(fontFamily = Sans, fontSize = 10.sp, fontWeight = FontWeight.W700, letterSpacing = .08.em)
    val LyricNow =
        TextStyle(
            fontFamily = Serif,
            fontSize = 30.sp,
            fontWeight = FontWeight.W600,
            color = SowColors.Cue,
            lineHeight = 42.sp,
        )
    val LyricNext =
        TextStyle(
            fontFamily = Serif,
            fontSize = 20.sp,
            fontWeight = FontWeight.W500,
            color = SowColors.Fg3,
            lineHeight = 29.sp,
        )
    val Button = TextStyle(fontFamily = Sans, fontSize = 15.sp, fontWeight = FontWeight.W600)
    val ButtonSmall = TextStyle(fontFamily = Sans, fontSize = 13.sp, fontWeight = FontWeight.W600)
}

object SowDims {
    val Space4 = 4.dp
    val Space8 = 8.dp
    val Space12 = 12.dp
    val Space16 = 16.dp
    val Space20 = 20.dp
    val Space24 = 24.dp
    val Space32 = 32.dp

    val RadiusSm = 10.dp
    val RadiusMd = 14.dp
    val RadiusLg = 18.dp

    const val MotionFast = 160
    const val MotionBase = 240
    const val MotionSlow = 340
}

private val SowDarkColorScheme: ColorScheme =
    darkColorScheme(
        primary = SowColors.Cue,
        onPrimary = SowColors.CueInk,
        primaryContainer = SowColors.CueSoft,
        onPrimaryContainer = SowColors.Cue,
        secondary = SowColors.Fg2,
        onSecondary = SowColors.Ink,
        secondaryContainer = SowColors.Surface2,
        onSecondaryContainer = SowColors.Fg,
        tertiary = SowColors.Ok,
        onTertiary = SowColors.Ink,
        background = SowColors.Ink,
        onBackground = SowColors.Fg,
        surface = SowColors.Surface,
        onSurface = SowColors.Fg,
        surfaceVariant = SowColors.Surface2,
        onSurfaceVariant = SowColors.Fg2,
        surfaceContainer = SowColors.Surface,
        surfaceContainerHigh = SowColors.Surface2,
        surfaceContainerHighest = SowColors.Surface3,
        outline = SowColors.Line,
        outlineVariant = SowColors.LineSoft,
        error = SowColors.Bad,
        onError = SowColors.CueInk,
        errorContainer = SowColors.BadSoft,
        onErrorContainer = SowColors.Bad,
    )

val SowTypography =
    Typography(
        headlineLarge = SowType.PageTitle,
        headlineMedium = SowType.ScreenTitle,
        headlineSmall = SowType.ScreenTitle,
        titleLarge = SowType.SheetTitle,
        titleMedium = SowType.PanelTitle,
        titleSmall = SowType.RowLabel,
        bodyLarge = SowType.Body,
        bodyMedium = SowType.Body,
        bodySmall = SowType.Meta,
        labelLarge = SowType.RowLabel,
        labelMedium = SowType.Badge,
        labelSmall = SowType.Meta,
    )

@Composable
fun SowTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = SowDarkColorScheme,
        typography = SowTypography,
        content = content,
    )
}
