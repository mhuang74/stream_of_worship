package org.streamofworship.android.data.songsets

import kotlinx.serialization.SerializationException
import org.streamofworship.android.core.model.SongsetDetail
import org.streamofworship.android.core.model.SongsetsPage
import org.streamofworship.android.core.network.ApiErrorMapper
import org.streamofworship.android.core.network.ApiException
import retrofit2.Response
import java.io.IOException

interface SongsetsRepository {
    suspend fun listSongsets(
        limit: Int = 20,
        offset: Int = 0,
    ): SongsetsPage

    suspend fun getSongset(id: String): SongsetDetail
}

class HttpSongsetsRepository(
    private val api: SongsetsApi,
) : SongsetsRepository {
    override suspend fun listSongsets(
        limit: Int,
        offset: Int,
    ): SongsetsPage = execute { api.listSongsets(limit = limit, offset = offset) }

    override suspend fun getSongset(id: String): SongsetDetail = execute { api.getSongset(id) }
}

suspend fun <T : Any> execute(block: suspend () -> Response<T>): T =
    try {
        val response = block()
        if (!response.isSuccessful) {
            throw ApiErrorMapper.fromHttpError(response.code(), response.errorBody())
        }
        response.body()
            ?: throw ApiErrorMapper.malformed(IllegalStateException("Empty response body."))
    } catch (exception: IOException) {
        if (exception is ApiException) throw exception
        throw ApiErrorMapper.network(exception)
    } catch (exception: SerializationException) {
        throw ApiErrorMapper.malformed(exception)
    } catch (exception: IllegalArgumentException) {
        throw ApiErrorMapper.malformed(exception)
    }
