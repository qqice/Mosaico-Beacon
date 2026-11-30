#include "quota_monitor.h"
#include "token_history.h"
#include <cJSON.h>
#include <atomic>
#include <cmath>
#include <cstring>
#include <iterator>
#include <memory>
#include <new>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

namespace {
SemaphoreHandle_t mutex = nullptr;
QuotaMonitorSnapshot* current = nullptr;
std::atomic<uint32_t> revision{0};
bool number(const cJSON* root, const char* key, double low, double high, uint32_t& out)
{
    const auto* value = cJSON_GetObjectItemCaseSensitive(root, key);
    if (!cJSON_IsNumber(value) || !std::isfinite(value->valuedouble) ||
        value->valuedouble < low || value->valuedouble > high ||
        std::floor(value->valuedouble) != value->valuedouble) return false;
    out = static_cast<uint32_t>(value->valuedouble);
    return true;
}
template <std::size_t N>
bool text(const cJSON* root, const char* key, char (&out)[N], bool empty = true)
{
    const auto* value = cJSON_GetObjectItemCaseSensitive(root, key);
    if (!cJSON_IsString(value) || !value->valuestring) return false;
    const auto length = std::strlen(value->valuestring);
    if (length >= N || (!empty && !length)) return false;
    // The wire normalizer emits printable ASCII for the bundled device fonts.
    for (std::size_t i = 0; i < length; ++i)
        if (static_cast<unsigned char>(value->valuestring[i]) < 32 ||
            static_cast<unsigned char>(value->valuestring[i]) > 126) return false;
    std::memcpy(out, value->valuestring, length + 1);
    return true;
}
QuotaMonitorApiCredit readApiCredit(const cJSON* root)
{
    const auto* source = cJSON_GetObjectItemCaseSensitive(root, "api_credit");
    if (!source) return {};
    const QuotaMonitorApiCredit unavailable{true};
    QuotaMonitorApiCredit credit{true};
    char state[12]{};
    if (!cJSON_IsObject(source) || !text(source, "state", state, false) ||
        !number(source, "remaining_cents", 0, UINT32_MAX, credit.remainingCents) ||
        !number(source, "expires_epoch", 0, UINT32_MAX, credit.expiresEpoch) ||
        !number(source, "captured_epoch", 0, UINT32_MAX, credit.capturedEpoch)) return unavailable;
    if (std::strcmp(state, "ok") == 0) credit.state = ApiCreditState::Ok;
    else if (std::strcmp(state, "stale") == 0) credit.state = ApiCreditState::Stale;
    else if (std::strcmp(state, "reauth") == 0) credit.state = ApiCreditState::Reauth;
    else if (std::strcmp(state, "forbidden") == 0) credit.state = ApiCreditState::Forbidden;
    else if (std::strcmp(state, "unavailable") != 0) return unavailable;
    if ((!credit.capturedEpoch && (credit.remainingCents || credit.expiresEpoch ||
                                   credit.state == ApiCreditState::Ok)) ||
        (credit.remainingCents && !credit.expiresEpoch) ||
        (credit.expiresEpoch && credit.expiresEpoch <= credit.capturedEpoch)) return unavailable;
    return credit;
}
AgyQuota readAgy(const cJSON* root, uint32_t now)
{
    AgyQuota quota{};
    const auto* source = cJSON_GetObjectItemCaseSensitive(root, "agy");
    char state[12]{};
    if (!cJSON_IsObject(source) || !text(source, "state", state, false)) return {};
    if (!std::strcmp(state,"observed")) quota.state = AgyQuotaState::Observed;
    else if (!std::strcmp(state,"stale")) quota.state = AgyQuotaState::Stale;
    else return {};
    if (!number(source,"observed_epoch",1,now,quota.observedEpoch)) return {};
    const auto* groups = cJSON_GetObjectItemCaseSensitive(source,"groups");
    const int count = cJSON_GetArraySize(groups);
    if (!cJSON_IsArray(groups) || count > static_cast<int>(quota.groups.size())) return {};
    unsigned found = 0;
    for (int i = 0; i < count; ++i) {
        const auto* group = cJSON_GetArrayItem(groups,i);
        char id[16]{};
        if (!cJSON_IsObject(group) || !text(group,"id",id,false)) continue;
        const size_t index = !std::strcmp(id,"gemini") ? 0 : !std::strcmp(id,"third_party") ? 1 : 2;
        if (index >= quota.groups.size()) continue;
        if (found & (1u<<index)) { quota.groups[index] = {}; continue; }
        found |= 1u<<index;
        const auto* windows = cJSON_GetObjectItemCaseSensitive(group,"windows");
        if (!cJSON_IsObject(windows)) continue;
        for (size_t w = 0; w < 2; ++w) {
            const auto* window = cJSON_GetObjectItemCaseSensitive(windows,w ? "7d" : "5h");
            uint32_t bp = 0, reset = 0;
            if (!cJSON_IsObject(window) || !text(window,"state",state,false) || std::strcmp(state,"known") ||
                !number(window,"remaining_bp",0,10000,bp) || !number(window,"reset_epoch",now,UINT32_MAX,reset) || reset == now) continue;
            quota.groups[index].windows[w] = {true,static_cast<uint16_t>(bp),w ? 10080u : 300u,reset};
        }
    }
    return quota;
}

bool parseCodex(const cJSON* root, QuotaMonitorSnapshot& next)
{
    uint32_t resetCredits = 0;
    const auto* buckets = cJSON_GetObjectItemCaseSensitive(root, "buckets");
    const auto* truncated = cJSON_GetObjectItemCaseSensitive(root, "truncated");
    const auto* credits = cJSON_GetObjectItemCaseSensitive(root, "reset_credits");
    if (!cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(root, "available")) ||
        !number(root, "captured_epoch", 1, UINT32_MAX, next.capturedEpoch) ||
        !number(root, "age_seconds", 0, 120, next.ageSecondsAtReceipt) ||
        !cJSON_IsArray(buckets) || cJSON_GetArraySize(buckets) < 1 ||
        cJSON_GetArraySize(buckets) > static_cast<int>(QuotaMonitorMaxBuckets) ||
        !cJSON_IsBool(truncated)) return false;
    next.bucketCount = static_cast<uint8_t>(cJSON_GetArraySize(buckets));
    if (!number(root, "total_buckets", next.bucketCount, UINT32_MAX, next.totalBuckets)) return false;
    next.truncated = cJSON_IsTrue(truncated);
    if (next.truncated != (next.totalBuckets > next.bucketCount)) return false;
    if (!cJSON_IsNull(credits)) {
        if (!number(root, "reset_credits", 0, UINT16_MAX, resetCredits)) return false;
        next.resetCreditsKnown = true;
        next.resetCredits = static_cast<uint16_t>(resetCredits);
    }
    for (std::size_t i = 0; i < next.bucketCount; ++i) {
        const auto* bucket = cJSON_GetArrayItem(buckets, static_cast<int>(i));
        auto& destination = next.buckets[i];
        if (!cJSON_IsObject(bucket) || !text(bucket, "id", destination.id, false) ||
            !text(bucket, "name", destination.name, false) || !text(bucket, "plan", destination.plan) ||
            !text(bucket, "reached", destination.reached)) return false;
        for (std::size_t previous = 0; previous < i; ++previous)
            if (std::strcmp(next.buckets[previous].id, destination.id) == 0) return false;
        const auto* windows = cJSON_GetObjectItemCaseSensitive(bucket, "windows");
        if (!cJSON_IsArray(windows) || cJSON_GetArraySize(windows) != 2) return false;
        for (std::size_t w = 0; w < 2; ++w) {
            const auto* source = cJSON_GetArrayItem(windows, static_cast<int>(w));
            if (cJSON_IsNull(source)) continue;
            uint32_t remaining = 0;
            auto& window = destination.windows[w];
            if (!cJSON_IsObject(source) || !number(source, "remaining_bp", 0, 10000, remaining) ||
                !number(source, "duration_minutes", 0, UINT32_MAX, window.durationMinutes) ||
                !number(source, "reset_epoch", 0, UINT32_MAX, window.resetEpoch)) return false;
            window.remainingBasisPoints = static_cast<uint16_t>(remaining);
            window.available = true;
        }
        const auto* credit = cJSON_GetObjectItemCaseSensitive(bucket, "credits");
        if (!cJSON_IsNull(credit)) {
            const auto* unlimited = cJSON_GetObjectItemCaseSensitive(credit, "unlimited");
            const auto* balance = cJSON_GetObjectItemCaseSensitive(credit, "balance");
            const auto* available = cJSON_GetObjectItemCaseSensitive(credit, "has_credits");
            if (!cJSON_IsObject(credit) || !cJSON_IsBool(unlimited) ||
                (available && !cJSON_IsBool(available))) return false;
            destination.creditsKnown = true;
            destination.creditsUnlimited = cJSON_IsTrue(unlimited);
            destination.creditsAvailabilityKnown = available != nullptr;
            destination.creditsAvailable = cJSON_IsTrue(available);
            if (!cJSON_IsNull(balance)) {
                if (!text(credit, "balance", destination.creditBalance, false)) return false;
                bool dot = false, digit = false;
                for (const char* p = destination.creditBalance; *p; ++p) {
                    if (*p == '.' && !dot) dot = true;
                    else if (*p >= '0' && *p <= '9') digit = true;
                    else return false;
                }
                if (!digit) return false;
            }
        }
    }
    return true;
}

bool parse(const char* json, std::size_t length, QuotaMonitorSnapshot& next)
{
    if (!json || !length || length > 8192 || !JsonNestingValid(json, length)) return false;
    std::unique_ptr<cJSON, decltype(&cJSON_Delete)> root(cJSON_ParseWithLength(json, length), cJSON_Delete);
    uint32_t version = 0;
    if (!cJSON_IsObject(root.get()) || !number(root.get(),"version",2,3,version)) return false;
    next.available = parseCodex(root.get(),next);
    if (!next.available) {
        if (version == 2) return false;
        next.capturedEpoch = next.ageSecondsAtReceipt = next.totalBuckets = next.bucketCount = 0;
        next.truncated = next.resetCreditsKnown = false;
        next.resetCredits = 0;
    }
    // Optional providers cannot invalidate the base Codex data, or each other.
    next.apiCredit = readApiCredit(root.get());
    if (version == 3) {
        if (!number(root.get(),"server_epoch",1,UINT32_MAX,next.serverEpoch)) return next.available;
        next.agy = readAgy(root.get(),next.serverEpoch);
    }
    return next.available || next.serverEpoch != 0;
}
}

bool InitQuotaMonitor()
{
    if (!mutex) mutex = xSemaphoreCreateMutex();
    return mutex != nullptr;
}
uint32_t QuotaMonitorRevision() { return revision.load(); }
bool ApplyQuotaMonitor(const char* json, std::size_t length, uint32_t receivedAtMs, QuotaMonitorApplied* applied)
{
    if (applied) *applied = {};
    if (!mutex) return false;
    std::unique_ptr<QuotaMonitorSnapshot> next(new (std::nothrow) QuotaMonitorSnapshot());
    if (!next || !parse(json, length, *next)) return false;
    QuotaMonitorApplied offered{next->available,false};
    for (const auto& group : next->agy.groups) for (const auto& window : group.windows)
        offered.agy |= window.available;
    next->receivedAtMs = receivedAtMs;
    if (xSemaphoreTake(mutex, pdMS_TO_TICKS(50)) != pdTRUE) return false;
    next->receivedAtUs = static_cast<uint64_t>(esp_timer_get_time());
    if (next->serverEpoch) next->serverReceivedAtUs = next->receivedAtUs;
    if (current) {
        if (next->capturedEpoch < current->capturedEpoch) {
            // Keep the original timestamp; an AGY-only response cannot make
            // an older Codex quota fresh, or replace what the user saw.
            next->buckets = current->buckets;
            next->bucketCount = current->bucketCount;
            next->totalBuckets = current->totalBuckets;
            next->truncated = current->truncated;
            next->resetCreditsKnown = current->resetCreditsKnown;
            next->resetCredits = current->resetCredits;
            next->capturedEpoch = current->capturedEpoch;
            next->ageSecondsAtReceipt = current->ageSecondsAtReceipt;
            next->receivedAtMs = current->receivedAtMs;
            next->receivedAtUs = current->receivedAtUs;
            offered.codex = false;
        }
        if (next->serverEpoch < current->serverEpoch) {
            next->agy = current->agy;
            next->serverEpoch = current->serverEpoch;
            next->serverReceivedAtUs = current->serverReceivedAtUs;
            offered.agy = false;
        }
    }
    next->revision = current ? current->revision + 1 : 1;
    auto* old = current;
    current = next.release();
    revision.store(current->revision);
    xSemaphoreGive(mutex);
    delete old;
    if (applied) *applied = offered;
    return true;
}
bool CopyQuotaMonitor(QuotaMonitorSnapshot& out, uint32_t nowMs)
{
    if (!mutex || xSemaphoreTake(mutex, pdMS_TO_TICKS(10)) != pdTRUE) return false;
    const bool valid = current != nullptr;
    if (valid) out = *current;
    const uint64_t nowUs = static_cast<uint64_t>(esp_timer_get_time());
    xSemaphoreGive(mutex);
    if (!valid) return false;
    (void)nowMs; // Kept for caller compatibility; millis wraps while this cache can outlive a view.
    const uint64_t elapsedUs = nowUs >= out.receivedAtUs ? nowUs - out.receivedAtUs : 0;
    out.ageMilliseconds = static_cast<uint64_t>(out.ageSecondsAtReceipt) * 1000U + elapsedUs / 1000U;
    const uint64_t age = out.ageMilliseconds / 1000U;
    out.ageSeconds = static_cast<uint32_t>(age > UINT32_MAX ? UINT32_MAX : age);
    out.stale = age > 130;
    out.available = out.capturedEpoch != 0 && age <= 600;
    const uint64_t wallAge = nowUs >= out.serverReceivedAtUs ? (nowUs - out.serverReceivedAtUs) / 1000000U : 0;
    const uint64_t serverNow = out.serverEpoch + wallAge;
    if (out.serverEpoch && out.agy.observedEpoch) {
        if (serverNow > static_cast<uint64_t>(out.agy.observedEpoch) + 900U) out.agy.state = AgyQuotaState::Stale;
        for (auto& group : out.agy.groups) for (auto& window : group.windows)
            if (window.available && window.resetEpoch <= serverNow) window.available = false;
    }
    return true;
}
bool QuotaMonitorRejectionSelfTest()
{
    std::unique_ptr<QuotaMonitorSnapshot> temporary(new (std::nothrow) QuotaMonitorSnapshot());
    if (!temporary) return false;
    constexpr char valid[] = "{\"version\":2,\"available\":true,\"captured_epoch\":100,\"age_seconds\":0,"
        "\"total_buckets\":1,\"truncated\":false,\"reset_credits\":null,\"buckets\":[{\"id\":\"codex\","
        "\"name\":\"Codex\",\"plan\":\"pro\",\"reached\":\"\",\"credits\":null,\"windows\":[null,"
        "{\"remaining_bp\":9700,\"duration_minutes\":10080,\"reset_epoch\":1000}]}]}";
    if (!parse(valid, sizeof(valid) - 1, *temporary) || temporary->resetCreditsKnown ||
        temporary->apiCredit.present || temporary->buckets[0].windows[0].available ||
        temporary->buckets[0].windows[1].remainingBasisPoints != 9700)
        return false;
    constexpr char agyOnly[] = "{\"version\":3,\"available\":false,\"server_epoch\":1796031001,"
        "\"agy\":{\"state\":\"observed\",\"observed_epoch\":1796030601,\"groups\":[{\"id\":\"gemini\","
        "\"windows\":{\"5h\":{\"state\":\"known\",\"remaining_bp\":0,\"reset_epoch\":1796031305},"
        "\"7d\":{\"state\":\"known\",\"remaining_bp\":7247,\"reset_epoch\":1796600105}}},"
        "{\"id\":\"third_party\",\"windows\":{\"5h\":{\"state\":\"known\","
        "\"remaining_bp\":10000,\"reset_epoch\":0}}}]}}";
    {
        std::unique_ptr<QuotaMonitorSnapshot> independent(new (std::nothrow) QuotaMonitorSnapshot());
        if (!independent || !parse(agyOnly,sizeof(agyOnly)-1,*independent) || independent->available ||
            independent->bucketCount || independent->serverEpoch!=1796031001 ||
            independent->agy.state!=AgyQuotaState::Observed ||
            !independent->agy.groups[0].windows[0].available ||
            independent->agy.groups[0].windows[0].remainingBasisPoints!=0 ||
            independent->agy.groups[0].windows[0].durationMinutes!=300 ||
            independent->agy.groups[0].windows[1].remainingBasisPoints!=7247 ||
            independent->agy.groups[1].windows[0].available) return false;
    }
    struct ApiFixture {
        const char* value;
        ApiCreditState state;
        uint32_t remaining, expires, captured;
    };
    static constexpr ApiFixture apiFixtures[] = {
        {"{\"state\":\"ok\",\"remaining_cents\":7700,\"expires_epoch\":200,\"captured_epoch\":100}", ApiCreditState::Ok, 7700, 200, 100},
        {"{\"state\":\"ok\",\"remaining_cents\":0,\"expires_epoch\":0,\"captured_epoch\":100}", ApiCreditState::Ok, 0, 0, 100},
        {"{\"state\":\"reauth\",\"remaining_cents\":7700,\"expires_epoch\":200,\"captured_epoch\":100}", ApiCreditState::Reauth, 7700, 200, 100},
        {"{\"state\":\"forbidden\",\"remaining_cents\":0,\"expires_epoch\":0,\"captured_epoch\":0}", ApiCreditState::Forbidden, 0, 0, 0},
        {"{\"state\":\"ok\",\"remaining_cents\":-1,\"expires_epoch\":200,\"captured_epoch\":100}", ApiCreditState::Unavailable, 0, 0, 0},
        {"{\"state\":\"ok\",\"remaining_cents\":0,\"expires_epoch\":0,\"captured_epoch\":0}", ApiCreditState::Unavailable, 0, 0, 0},
        {"{\"state\":\"ok\",\"remaining_cents\":7700,\"expires_epoch\":90,\"captured_epoch\":100}", ApiCreditState::Unavailable, 0, 0, 0},
        {"{\"state\":\"bad\",\"remaining_cents\":7700,\"expires_epoch\":200,\"captured_epoch\":100}", ApiCreditState::Unavailable, 0, 0, 0},
        {"null", ApiCreditState::Unavailable, 0, 0, 0},
    };
    for (const auto& fixture : apiFixtures) {
        std::unique_ptr<cJSON, decltype(&cJSON_Delete)> data(cJSON_Parse(valid), cJSON_Delete);
        std::unique_ptr<cJSON, decltype(&cJSON_Delete)> api(cJSON_Parse(fixture.value), cJSON_Delete);
        if (!data || !api || !cJSON_AddItemToObject(data.get(), "api_credit", api.get())) return false;
        api.release();
        std::unique_ptr<char, decltype(&cJSON_free)> serialized(cJSON_PrintUnformatted(data.get()), cJSON_free);
        if (!serialized || !parse(serialized.get(), std::strlen(serialized.get()), *temporary)) return false;
        const auto& actual = temporary->apiCredit;
        if (!actual.present || actual.state != fixture.state || actual.remainingCents != fixture.remaining ||
            actual.expiresEpoch != fixture.expires || actual.capturedEpoch != fixture.captured ||
            temporary->buckets[0].windows[1].remainingBasisPoints != 9700) return false;
    }
    // An old v2 credits object is still usable for balance display, but does
    // not supply the explicit availability bit. Non-bool bits are rejected.
    constexpr const char* creditFixtures[] = {
        "{\"unlimited\":false,\"balance\":\"12.50\"}",
        "{\"unlimited\":false,\"balance\":\"12.50\",\"has_credits\":true}",
        "{\"unlimited\":false,\"balance\":null,\"has_credits\":false}",
        "{\"unlimited\":false,\"balance\":null,\"has_credits\":1}",
        "{\"unlimited\":false,\"balance\":null,\"has_credits\":null}",
    };
    for (std::size_t i = 0; i < std::size(creditFixtures); ++i) {
        std::unique_ptr<cJSON, decltype(&cJSON_Delete)> data(cJSON_Parse(valid), cJSON_Delete);
        std::unique_ptr<cJSON, decltype(&cJSON_Delete)> credit(cJSON_Parse(creditFixtures[i]), cJSON_Delete);
        if (!data || !credit) return false;
        auto* bucket = cJSON_GetArrayItem(cJSON_GetObjectItemCaseSensitive(data.get(), "buckets"), 0);
        if (!cJSON_ReplaceItemInObjectCaseSensitive(bucket, "credits", credit.get())) return false;
        credit.release();
        std::unique_ptr<char, decltype(&cJSON_free)> serialized(cJSON_PrintUnformatted(data.get()), cJSON_free);
        temporary->buckets[0] = {};
        if (!serialized || parse(serialized.get(), std::strlen(serialized.get()), *temporary) != (i < 3)) return false;
        if (i < 3) {
            const auto& value = temporary->buckets[0];
            if (!value.creditsKnown || value.creditsAvailabilityKnown != (i != 0) ||
                value.creditsAvailable != (i == 1)) return false;
        }
    }
    constexpr char invalid[] = "{\"version\":2,\"available\":true,\"buckets\":[]}";
    if (parse(invalid, sizeof(invalid) - 1, *temporary) ||
        parse(valid, 8193, *temporary) || parse("[[[[[[[[[]]]]]]]]]", 18, *temporary)) return false;
    for (int test = 0; test < 6; ++test) {
        std::unique_ptr<cJSON, decltype(&cJSON_Delete)> data(cJSON_Parse(valid), cJSON_Delete);
        if (!data) return false;
        auto* buckets = cJSON_GetObjectItemCaseSensitive(data.get(), "buckets");
        auto* bucket = cJSON_GetArrayItem(buckets, 0);
        auto* window = cJSON_GetArrayItem(cJSON_GetObjectItemCaseSensitive(bucket, "windows"), 1);
        switch (test) {
        case 0: cJSON_ReplaceItemInObjectCaseSensitive(window, "remaining_bp", cJSON_CreateNumber(10001)); break;
        case 1: cJSON_ReplaceItemInObjectCaseSensitive(window, "reset_epoch", cJSON_CreateBool(true)); break;
        case 2: cJSON_ReplaceItemInObjectCaseSensitive(window, "duration_minutes", cJSON_CreateNumber(-1)); break;
        case 3: cJSON_ReplaceItemInObjectCaseSensitive(data.get(), "reset_credits", cJSON_CreateNumber(65536)); break;
        case 4: cJSON_ReplaceItemInObjectCaseSensitive(bucket, "name", cJSON_CreateString("bad\nname")); break;
        case 5:
            cJSON_AddItemToArray(buckets, cJSON_Duplicate(bucket, true));
            cJSON_SetNumberValue(cJSON_GetObjectItemCaseSensitive(data.get(), "total_buckets"), 2);
            break;
        }
        std::unique_ptr<char, decltype(&cJSON_free)> serialized(cJSON_PrintUnformatted(data.get()), cJSON_free);
        if (!serialized || parse(serialized.get(), std::strlen(serialized.get()), *temporary)) return false;
    }
    return true;
}
