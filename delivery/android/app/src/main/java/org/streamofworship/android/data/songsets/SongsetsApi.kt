package org.streamofworship.android.data.songsets

import org.streamofworship.android.core.model.SongsetDetail
import org.streamofworship.android.core.model.SongsetsPage
import retrofit2.Response
import retrofit2.http.GET
import retrofit2.http.Path
import retrofit2.http.Query

interface SongsetsApi {
    @GET("api/songsets")
    suspend fun listSongsets(
        @Query("limit") limit: Int,
        @Query("offset") offset: Int,
    ): Response<SongsetsPage>

    @GET("api/songsets/{id}")
    suspend fun getSongset(
        @Path("id") id: String,
    ): Response<SongsetDetail>
}
