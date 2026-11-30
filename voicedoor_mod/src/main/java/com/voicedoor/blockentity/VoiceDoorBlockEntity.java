package com.voicedoor.blockentity;

import com.voicedoor.VoiceDoorMod;
import com.voicedoor.api.VoiceApiClient;
import com.voicedoor.block.VoiceDoorBlock;
import com.voicedoor.config.VoiceDoorConfig;
import com.voicedoor.network.ModNetwork;
import com.voicedoor.network.S2CStatusPacket;
import com.voicedoor.voice.VoiceChatPlugin;
import net.minecraft.core.BlockPos;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.ListTag;
import net.minecraft.nbt.Tag;
import net.minecraft.ChatFormatting;
import net.minecraft.network.Connection;
import net.minecraft.network.chat.Component;
import net.minecraft.network.protocol.game.ClientboundBlockEntityDataPacket;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import org.jetbrains.annotations.Nullable;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/**
 * Block entity VoiceDoor: menyimpan pemilik pintu dan menjalankan alur verifikasi.
 *
 * <p>Alur satu percobaan buka pintu:
 * <ol>
 *   <li>Pemain mengklik pintu. Cooldown dicek.</li>
 *   <li>Server meminta challenge sekali-pakai dari Python API ({@code POST /challenge}).</li>
 *   <li>Sesi rekaman dimulai lewat Simple Voice Chat, terikat ke pintu ini dan challenge itu.</li>
 *   <li>Setelah audio terkumpul, dikirim ke {@code POST /verify} bersama challenge-nya.</li>
 *   <li>Kalau diterima, pintu terbuka sampai diklik lagi untuk ditutup.</li>
 * </ol>
 *
 * <p>Challenge di langkah 2 yang mencegah rekaman suara pemilik dipakai ulang: audio tanpa
 * challenge yang valid dan belum terpakai akan ditolak server.
 *
 * <p>Setelah terbuka, pintu tetap terbuka sampai seseorang mengkliknya lagi. Menutup
 * tidak butuh verifikasi apa pun; begitu tertutup, pintu terkunci lagi dan membukanya
 * butuh verifikasi suara baru. Status buka/tutup disimpan di blockstate {@code OPEN}.
 *
 * <p>Yang disimpan ke NBT: pemilik, daftar pemain berizin, dan override URL API.
 */
public class VoiceDoorBlockEntity extends BlockEntity {

    // Data tersimpan
    private UUID ownerUUID = null;
    private String ownerName = "";
    private final Set<UUID> authorizedPlayers = new HashSet<>();
    /** Override URL API khusus pintu ini. Kosong berarti memakai config server. */
    private String apiUrlOverride = "";

    // State runtime
    private final Map<UUID, Integer> verificationCooldowns = new HashMap<>();

    public VoiceDoorBlockEntity(BlockPos pos, BlockState state) {
        super(ModBlockEntities.VOICE_DOOR.get(), pos, state);
    }

    // -----------------------------------------------------------------------
    // Tick
    // -----------------------------------------------------------------------
    public static void tick(Level level, BlockPos pos, BlockState state, VoiceDoorBlockEntity be) {
        if (level.isClientSide) return;

        // Map cooldown biasanya kosong; lewati supaya tidak mengalokasikan iterator
        // 20x per detik per pintu tanpa ada yang dikerjakan.
        if (!be.verificationCooldowns.isEmpty()) {
            be.verificationCooldowns.entrySet().removeIf(entry -> {
                int remaining = entry.getValue() - 1;
                entry.setValue(remaining);
                return remaining <= 0;
            });
        }
    }

    // -----------------------------------------------------------------------
    // Interaksi pemain
    // -----------------------------------------------------------------------
    public void handlePlayerInteraction(ServerPlayer player, BlockPos pos, Level level) {
        // Pintu terbuka: klik = tutup, tanpa verifikasi. Setelah tertutup pintu terkunci lagi.
        if (isOpen()) {
            closeDoor(level, pos);
            player.sendSystemMessage(Component.translatable("message.voicedoor.door_closed"));
            return;
        }

        if (ownerUUID == null || ownerName.isEmpty()) {
            player.sendSystemMessage(Component.translatable("message.voicedoor.no_owner"));
            return;
        }

        if (ModNetwork.hasModInstalled(player)) {
            ModNetwork.sendTo(player, new com.voicedoor.network.S2COpenVoiceScreenPacket(pos, false, ownerName, ""));
        } else {
            // Client tanpa mod tidak bisa membuka GUI: langsung rekam berdurasi tetap lewat chat.
            startVerificationSession(player, pos, level, false);
        }
    }

    public static void startSessionFromGui(ServerPlayer player, BlockPos pos) {
        Level level = player.level();
        BlockEntity be = level.getBlockEntity(pos);
        VoiceDoorBlockEntity door = null;
        if (be instanceof VoiceDoorBlockEntity d) {
            door = d;
        } else {
            BlockEntity below = level.getBlockEntity(pos.below());
            if (below instanceof VoiceDoorBlockEntity d) {
                door = d;
            }
        }
        if (door != null) {
            door.startVerificationSession(player, pos, level, true);
        }
    }

    // -----------------------------------------------------------------------
    // Registrasi lewat GUI
    // -----------------------------------------------------------------------
    /** Durasi maksimum satu sample dari GUI; batas buffer VoiceChatPlugin adalah 20 detik. */
    public static final int GUI_MAX_RECORDING_MS = 20000;

    /** Berapa lama GUI registrasi boleh dipakai merekam setelah command dijalankan. */
    private static final long REGISTRATION_GRANT_MS = 10 * 60 * 1000L;

    private record RegistrationGrant(BlockPos pos, String memberName, long expiresAtMs) {
    }

    /**
     * Izin registrasi yang sudah lolos pengecekan di {@code /voicedoor register}.
     *
     * <p>Nama member disimpan di sini, bukan dikirim balik oleh client, supaya paket
     * {@code REGISTER_START} buatan sendiri tidak bisa dipakai mendaftarkan suara ke nama
     * orang lain.
     */
    private static final Map<UUID, RegistrationGrant> REGISTRATION_GRANTS = new java.util.concurrent.ConcurrentHashMap<>();

    /** Simpan izin registrasi lalu buka GUI registrasi di client pemain. */
    public static void openRegistrationScreen(ServerPlayer player, BlockPos pos, String memberName) {
        REGISTRATION_GRANTS.put(player.getUUID(), new RegistrationGrant(pos.immutable(), memberName,
                System.currentTimeMillis() + REGISTRATION_GRANT_MS));
        ModNetwork.sendTo(player, new com.voicedoor.network.S2COpenRegisterScreenPacket(
                pos, memberName, GUI_MAX_RECORDING_MS / 1000));
    }

    public static void startRegistrationFromGui(ServerPlayer player, BlockPos pos) {
        RegistrationGrant grant = REGISTRATION_GRANTS.get(player.getUUID());
        if (grant == null || !grant.pos().equals(pos) || System.currentTimeMillis() > grant.expiresAtMs()) {
            REGISTRATION_GRANTS.remove(player.getUUID());
            ModNetwork.sendTo(player, S2CStatusPacket.registerFail(
                    "Sesi registrasi kedaluwarsa. Jalankan /voicedoor register lagi."));
            return;
        }
        if (!VoiceDoorMod.VOICE_CHAT_AVAILABLE) {
            ModNetwork.sendTo(player, S2CStatusPacket.registerFail(
                    Component.translatable("message.voicedoor.no_voicechat").getString()));
            return;
        }
        if (VoiceChatPlugin.hasActiveSession(player.getUUID())) {
            ModNetwork.sendTo(player, S2CStatusPacket.registerFail(
                    Component.translatable("message.voicedoor.session_busy").getString()));
            return;
        }

        Level level = player.level();
        if (!(level.getBlockEntity(pos) instanceof VoiceDoorBlockEntity)) {
            ModNetwork.sendTo(player, S2CStatusPacket.registerFail(
                    Component.translatable("message.voicedoor.door_gone").getString()));
            return;
        }
        VoiceChatPlugin.startRegistrationSession(player, level, pos, grant.memberName(), GUI_MAX_RECORDING_MS);
        ModNetwork.sendTo(player, S2CStatusPacket.recordingStart("", GUI_MAX_RECORDING_MS / 1000));
    }

    public void startVerificationSession(ServerPlayer player, BlockPos pos, Level level, boolean fromGui) {
        UUID playerUUID = player.getUUID();
        if (ownerUUID == null || ownerName.isEmpty()) return;

        Integer cooldown = verificationCooldowns.get(playerUUID);
        if (cooldown != null && cooldown > 0) {
            player.sendSystemMessage(Component.translatable(
                    "message.voicedoor.cooldown", Math.max(1, cooldown / 20)));
            return;
        }

        if (!VoiceDoorMod.VOICE_CHAT_AVAILABLE) {
            player.sendSystemMessage(Component.translatable("message.voicedoor.no_voicechat"));
            return;
        }

        if (VoiceChatPlugin.hasActiveSession(playerUUID)) {
            player.sendSystemMessage(Component.translatable("message.voicedoor.session_busy"));
            return;
        }

        verificationCooldowns.put(playerUUID, VoiceDoorConfig.cooldownTicks());

        if (!VoiceDoorConfig.requireChallenge()) {
            beginRecording(player, pos, level, "", "", fromGui);
            return;
        }

        requestChallengeThenRecord(player, pos, level, fromGui);
    }

    /**
     * Minta challenge sekali-pakai, lalu mulai merekam.
     */
    private void requestChallengeThenRecord(ServerPlayer player, BlockPos pos, Level level, boolean fromGui) {
        String member = ownerName;
        boolean queued = VoiceApiClient.tryPostJsonAsync(
                "/challenge",
                VoiceApiClient.jsonObject("member", member),
                response -> runOnServer(level, () -> {
                    if (!player.isAlive() || player.hasDisconnected()) return;

                    if (!response.isSuccess()) {
                        player.sendSystemMessage(Component.translatable(
                                "message.voicedoor.challenge_failed", response.errorMessage()));
                        return;
                    }
                    String challengeId = response.optString("challenge_id", "");
                    if (challengeId.isEmpty()) {
                        player.sendSystemMessage(Component.translatable(
                                "message.voicedoor.challenge_failed", "challenge_id kosong"));
                        return;
                    }
                    String phrase = response.optBoolean("require_passphrase", false)
                            ? response.optString("phrase", "")
                            : "";
                    beginRecording(player, pos, level, challengeId, phrase, fromGui);
                }));

        if (!queued) {
            player.sendSystemMessage(Component.translatable("message.voicedoor.server_busy"));
            verificationCooldowns.remove(player.getUUID());
        }
    }

    private void beginRecording(ServerPlayer player, BlockPos pos, Level level,
                                String challengeId, String phrase, boolean fromGui) {
        int maxDurationMs = fromGui ? 20000 : VoiceDoorConfig.recordingMillis();
        VoiceChatPlugin.startSession(player, level, pos, false, challengeId, maxDurationMs);

        int seconds = maxDurationMs / 1000;
        if (phrase.isEmpty()) {
            player.sendSystemMessage(Component.translatable(
                    "message.voicedoor.speak_now", seconds));
        } else {
            player.sendSystemMessage(Component.translatable(
                    "message.voicedoor.speak_phrase", phrase, seconds));
        }
        ModNetwork.sendTo(player, S2CStatusPacket.recordingStart(phrase, seconds));
    }

    // -----------------------------------------------------------------------
    // Callback setelah rekaman selesai
    // -----------------------------------------------------------------------
    /** Kirim audio ke {@code /verify} dan buka pintu kalau server menerimanya. */
    public void onVoiceRecorded(ServerPlayer player, byte[] wavBytes, Level level, BlockPos doorPos,
                                String challengeId) {
        ModNetwork.sendTo(player, S2CStatusPacket.recordingStop());
        player.sendSystemMessage(Component.translatable("message.voicedoor.verifying"));

        VoiceApiClient.MultipartBody body = new VoiceApiClient.MultipartBody()
                .field("member", ownerName)
                .field("expected_speaker", ownerName)  // nama lama, untuk server versi sebelumnya
                .field("threshold", String.format(java.util.Locale.ROOT, "%.4f", VoiceDoorConfig.threshold()));
        if (!challengeId.isEmpty()) {
            body.field("challenge_id", challengeId);
        }
        body.file("audio", "voice.wav", "audio/wav", wavBytes);

        boolean queued = VoiceApiClient.tryPostFormAsync("/verify", body, response -> runOnServer(level, () -> {
            if (!player.isAlive() || player.hasDisconnected()) return;

            boolean accepted = response.isSuccess() && response.optBoolean("accepted",
                    response.optBoolean("is_owner", false));
            double similarity = response.optDouble("similarity", response.optDouble("confidence", 0.0));
            boolean voiceOk = response.has("voice_ok")
                    ? response.optBoolean("voice_ok", false)
                    : (similarity >= VoiceDoorConfig.threshold());
            boolean passwordOk = response.optBoolean("password_ok", true);
            boolean passphraseOk = response.optBoolean("passphrase_ok", true);
            String detectedSpeaker = response.optString("detected_speaker",
                    response.optString("speaker", ownerName));
            String transcript = response.optString("transcript", "");

            if (VoiceDoorConfig.logVerificationDetails()) {
                VoiceDoorMod.LOGGER.info(
                        "[VoiceDoor] {} di {} -> accepted={} voice_ok={} password_ok={} similarity={} speaker={} transcript=\"{}\" status={}",
                        player.getName().getString(), doorPos.toShortString(),
                        accepted, voiceOk, passwordOk,
                        String.format(java.util.Locale.ROOT, "%.4f", similarity),
                        detectedSpeaker, transcript, response.statusCode());
            }

            if (accepted) {
                player.sendSystemMessage(Component.translatable(
                        "message.voicedoor.accepted",
                        response.optString("member", ownerName),
                        String.format(java.util.Locale.ROOT, "%.0f", similarity * 100)));
                if (transcript != null && !transcript.trim().isEmpty()) {
                    player.sendSystemMessage(Component.literal("  [Terdengar: \"" + transcript + "\"]")
                            .withStyle(ChatFormatting.AQUA));
                }
                ModNetwork.sendTo(player, S2CStatusPacket.verificationResult(
                        true, similarity, detectedSpeaker, transcript, voiceOk, passwordOk, ""));
                openDoor(level, doorPos);
            } else {
                String reason = response.isSuccess()
                        ? buildRejectionReason(similarity, voiceOk, passwordOk, passphraseOk,
                                response.optString("error", ""), transcript)
                        : response.errorMessage();
                player.sendSystemMessage(Component.translatable("message.voicedoor.rejected", reason));
                if (transcript != null && !transcript.trim().isEmpty()) {
                    player.sendSystemMessage(Component.literal("  [Terdengar: \"" + transcript + "\"]")
                            .withStyle(ChatFormatting.YELLOW));
                }
                ModNetwork.sendTo(player, S2CStatusPacket.verificationResult(
                        false, similarity, detectedSpeaker, transcript, voiceOk, passwordOk, reason));
            }
        }));

        if (!queued) {
            player.sendSystemMessage(Component.translatable("message.voicedoor.server_busy"));
        }
    }

    /**
     * Bangun pesan penolakan yang menjelaskan secara detail apa yang salah:
     * suaranya, password/angkanya, atau keduanya.
     *
     * <p>Untuk bagian angka, pesan dari server ({@code error}) diutamakan karena lebih
     * tepat: server tahu kalau transkripsi gagal (internet mati), ada angka tambahan, atau
     * angka acak mana yang diminta. Flag {@code password_ok}/{@code passphrase_ok} hanya
     * cadangan untuk server versi lama yang tidak mengirim {@code error}.
     */
    public static String buildRejectionReason(double similarity, boolean voiceOk, boolean passwordOk,
                                              boolean passphraseOk, String serverError,
                                              String transcript) {
        StringBuilder reason = new StringBuilder();
        double threshold = VoiceDoorConfig.threshold();
        if (similarity < threshold) {
            reason.append(Component.translatable("message.voicedoor.reason_low_score",
                    String.format(java.util.Locale.ROOT, "%.0f", similarity * 100),
                    String.format(java.util.Locale.ROOT, "%.0f", threshold * 100))
                    .getString());
        } else if (!voiceOk) {
            reason.append("Suara bukan member/pemilik pintu");
        }
        String numberError = serverError == null ? "" : serverError.trim();
        if (numberError.endsWith(".")) {
            numberError = numberError.substring(0, numberError.length() - 1);
        }
        if (!numberError.isEmpty()) {
            if (reason.length() > 0) reason.append(" | ");
            reason.append(numberError);
        } else {
            if (!passwordOk) {
                if (reason.length() > 0) reason.append(" | ");
                reason.append("Password salah");
            }
            if (!passphraseOk) {
                if (reason.length() > 0) reason.append(" | ");
                reason.append("Angka passphrase salah");
            }
        }
        if (reason.length() == 0) {
            reason.append("Verifikasi gagal");
        }
        return reason.toString();
    }

    /** Kirim audio ke {@code /register} untuk mendaftarkan atau memperkuat voiceprint. */
    public void onVoiceRegistered(ServerPlayer player, byte[] wavBytes, Level level, BlockPos doorPos,
                                  String memberName) {
        ModNetwork.sendTo(player, S2CStatusPacket.recordingStop());

        String member = memberName.isEmpty() ? player.getName().getString() : memberName;
        VoiceApiClient.MultipartBody body = new VoiceApiClient.MultipartBody()
                .field("member", member)
                .file("audio", "voice.wav", "audio/wav", wavBytes);

        boolean queued = VoiceApiClient.tryPostFormAsync("/register", body, response -> runOnServer(level, () -> {
            if (!player.isAlive() || player.hasDisconnected()) return;

            if (!response.isSuccess()) {
                player.sendSystemMessage(Component.translatable(
                        "message.voicedoor.register_failed", response.errorMessage()));
                ModNetwork.sendTo(player, S2CStatusPacket.registerFail(response.errorMessage()));
                return;
            }

            double duration = response.optDouble("duration", 0.0);
            int samples = (int) response.optDouble("n_samples", 0);
            player.sendSystemMessage(Component.translatable(
                    "message.voicedoor.sample_saved",
                    String.format(java.util.Locale.ROOT, "%.1f", duration), member, samples));

            boolean enrolled = response.optBoolean("enrolled", false);
            String hint = response.optString("hint", "");

            StringBuilder summary = new StringBuilder(String.format(java.util.Locale.ROOT,
                    "%.1f detik tersimpan", duration));
            if (response.body() != null && response.body().get("enrollment") instanceof com.google.gson.JsonObject e
                    && e.get("cohesion") != null && e.get("cohesion").isJsonPrimitive()) {
                summary.append(String.format(java.util.Locale.ROOT, " | kohesi %.2f",
                        e.get("cohesion").getAsDouble()));
            }
            if (!hint.isEmpty()) {
                summary.append(" | ").append(hint);
            }
            ModNetwork.sendTo(player, S2CStatusPacket.registerOk(summary.toString(), samples));
            if (enrolled) {
                player.sendSystemMessage(Component.translatable("message.voicedoor.enrolled", member));
            } else if (!hint.isEmpty()) {
                player.sendSystemMessage(Component.translatable("message.voicedoor.enroll_pending", hint));
            }
            if (enrolled && !hint.isEmpty()) {
                player.sendSystemMessage(Component.translatable("message.voicedoor.enroll_hint", hint));
            }

            // Pemain pertama yang berhasil mendaftar menjadi pemilik pintu ini.
            if (ownerUUID == null && enrolled) {
                setOwner(player.getUUID(), member);
                player.sendSystemMessage(Component.translatable("message.voicedoor.now_owner"));
            }
        }));

        if (!queued) {
            player.sendSystemMessage(Component.translatable("message.voicedoor.server_busy"));
        }
    }

    /** Jalankan aksi di main thread server. Dipanggil dari thread HTTP. */
    private static void runOnServer(Level level, Runnable action) {
        if (level instanceof ServerLevel serverLevel) {
            serverLevel.getServer().execute(action);
        }
    }

    // -----------------------------------------------------------------------
    // Buka / tutup
    // -----------------------------------------------------------------------
    private void openDoor(Level level, BlockPos pos) {
        BlockState state = level.getBlockState(pos);
        if (state.getBlock() instanceof VoiceDoorBlock door) {
            door.setOpen(null, level, state, pos, true);
        }
    }

    private void closeDoor(Level level, BlockPos pos) {
        BlockState state = level.getBlockState(pos);
        if (state.getBlock() instanceof VoiceDoorBlock door && state.getValue(VoiceDoorBlock.OPEN)) {
            door.setOpen(null, level, state, pos, false);
        }
    }

    // -----------------------------------------------------------------------
    // Getter / setter
    // -----------------------------------------------------------------------
    @Nullable
    public UUID getOwnerUUID() {
        return ownerUUID;
    }

    public String getOwnerName() {
        return ownerName;
    }

    public boolean hasOwner() {
        return ownerUUID != null && !ownerName.isEmpty();
    }

    /** URL efektif: override pintu ini kalau ada, kalau tidak config server. */
    public String getApiUrl() {
        return apiUrlOverride.isEmpty() ? VoiceDoorConfig.apiUrl() : apiUrlOverride;
    }

    public boolean hasApiUrlOverride() {
        return !apiUrlOverride.isEmpty();
    }

    public void setApiUrlOverride(String url) {
        this.apiUrlOverride = url == null ? "" : url.trim();
        setChanged();
    }

    public void setOwner(@Nullable UUID uuid, String name) {
        this.ownerUUID = uuid;
        this.ownerName = name == null ? "" : name;
        setChanged();
    }

    public void clearOwner() {
        this.ownerUUID = null;
        this.ownerName = "";
        this.authorizedPlayers.clear();
        setChanged();
    }

    public void addAuthorizedPlayer(UUID uuid) {
        authorizedPlayers.add(uuid);
        setChanged();
    }

    public boolean removeAuthorizedPlayer(UUID uuid) {
        boolean removed = authorizedPlayers.remove(uuid);
        if (removed) setChanged();
        return removed;
    }

    public Set<UUID> getAuthorizedPlayers() {
        return Set.copyOf(authorizedPlayers);
    }

    /**
     * Apakah {@code uuid} termasuk pemilik atau pemain berizin.
     *
     * <p>Ini TIDAK melewati verifikasi suara - daftar izin menentukan siapa yang boleh
     * mencoba membuka pintu dengan suaranya sendiri, bukan siapa yang boleh masuk tanpa
     * bicara. Pintu tetap selalu meminta verifikasi.
     */
    public boolean isAuthorized(UUID uuid) {
        return uuid.equals(ownerUUID) || authorizedPlayers.contains(uuid);
    }

    public boolean isOpen() {
        BlockState state = getBlockState();
        return state.hasProperty(VoiceDoorBlock.OPEN) && state.getValue(VoiceDoorBlock.OPEN);
    }

    // -----------------------------------------------------------------------
    // NBT
    // -----------------------------------------------------------------------
    @Override
    protected void saveAdditional(CompoundTag tag) {
        super.saveAdditional(tag);
        if (ownerUUID != null) {
            tag.putUUID("OwnerUUID", ownerUUID);
        }
        tag.putString("OwnerName", ownerName);
        tag.putString("ApiUrlOverride", apiUrlOverride);

        ListTag list = new ListTag();
        for (UUID uuid : authorizedPlayers) {
            CompoundTag entry = new CompoundTag();
            entry.putUUID("Id", uuid);
            list.add(entry);
        }
        tag.put("Authorized", list);
    }

    @Override
    public void load(CompoundTag tag) {
        super.load(tag);
        ownerUUID = tag.hasUUID("OwnerUUID") ? tag.getUUID("OwnerUUID") : null;
        ownerName = tag.getString("OwnerName");
        apiUrlOverride = tag.getString("ApiUrlOverride");

        authorizedPlayers.clear();
        if (tag.contains("Authorized", Tag.TAG_LIST)) {
            ListTag list = tag.getList("Authorized", Tag.TAG_COMPOUND);
            for (int i = 0; i < list.size(); i++) {
                CompoundTag entry = list.getCompound(i);
                if (entry.hasUUID("Id")) {
                    authorizedPlayers.add(entry.getUUID("Id"));
                }
            }
        } else if (tag.contains("AuthorizedPlayers", Tag.TAG_COMPOUND)) {
            // Format lama: CompoundTag dengan auth_0..auth_N dan sebuah "count".
            CompoundTag legacy = tag.getCompound("AuthorizedPlayers");
            int count = legacy.getInt("count");
            for (int i = 0; i < count; i++) {
                if (legacy.hasUUID("auth_" + i)) {
                    authorizedPlayers.add(legacy.getUUID("auth_" + i));
                }
            }
        }

        // Migrasi dari versi yang menyimpan URL penuh dengan kunci lama.
        if (apiUrlOverride.isEmpty() && tag.contains("ApiUrl")) {
            String legacyUrl = tag.getString("ApiUrl");
            if (!legacyUrl.isEmpty() && !legacyUrl.equals(VoiceDoorConfig.apiUrl())) {
                apiUrlOverride = legacyUrl;
            }
        }
    }

    /**
     * Hanya kirim ke client apa yang dibutuhkan untuk render.
     *
     * <p>Versi lama mengirim seluruh NBT lewat {@code saveWithoutMetadata()}, sehingga
     * setiap client bisa membaca UUID pemilik dan URL API tiap pintu.
     */
    @Override
    public CompoundTag getUpdateTag() {
        CompoundTag tag = new CompoundTag();
        tag.putString("OwnerName", ownerName);
        return tag;
    }

    @Nullable
    @Override
    public ClientboundBlockEntityDataPacket getUpdatePacket() {
        return ClientboundBlockEntityDataPacket.create(this);
    }

    @Override
    public void onDataPacket(Connection net, ClientboundBlockEntityDataPacket pkt) {
        CompoundTag tag = pkt.getTag();
        if (tag != null) {
            ownerName = tag.getString("OwnerName");
        }
    }

    // -----------------------------------------------------------------------
    // Util
    // -----------------------------------------------------------------------
    /** Daftar pemain berizin sebagai list agar mudah ditampilkan command. */
    public List<UUID> authorizedList() {
        return new ArrayList<>(authorizedPlayers);
    }
}
