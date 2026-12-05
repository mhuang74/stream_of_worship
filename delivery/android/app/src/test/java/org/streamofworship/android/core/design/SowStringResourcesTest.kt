package org.streamofworship.android.core.design

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

class SowStringResourcesTest {
    @Test
    fun `english and traditional chinese resources declare identical keys`() {
        val english = stringNames(resourceFile("values/strings.xml"))
        val traditionalChinese = stringNames(resourceFile("values-zh-rTW/strings.xml"))

        assertTrue(english.isNotEmpty())
        assertTrue(traditionalChinese.isNotEmpty())
        assertEquals(english, traditionalChinese)
    }

    private fun resourceFile(relativePath: String): File =
        listOf(File("src/main/res/$relativePath"), File("app/src/main/res/$relativePath"))
            .firstOrNull(File::isFile)
            ?: error("String resource not found: $relativePath (user.dir=${System.getProperty("user.dir")})")

    private fun stringNames(file: File): List<String> {
        val document = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file)
        val nodes = document.getElementsByTagName("string")
        return (0 until nodes.length)
            .map { (nodes.item(it) as Element).getAttribute("name") }
            .sorted()
    }
}
