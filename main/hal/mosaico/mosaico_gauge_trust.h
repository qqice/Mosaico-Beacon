#pragma once

#include "mosaico_gauge_model.h"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <optional>

namespace mosaico_gauge_trust {
enum class Trust : uint8_t { Unknown, Untrusted, Trusted };
enum class Source : uint8_t { VoltageFallback, SoftwareEstimated, Hardware };
enum class TrustWrite : uint8_t { None, Save, Clear };

struct Reading {
    Source source = Source::VoltageFallback;
    std::optional<uint8_t> percent;
    uint16_t voltageMv = 0;
    void format(char* text, size_t size, bool chargeSoon = false) const
    {
        if (percent)
            std::snprintf(text,size,"%s%s%u%%",chargeSoon ? "CHARGE " : "",
                source == Source::SoftwareEstimated ? "~" : "",unsigned(*percent));
        else if (voltageMv)
            std::snprintf(text,size,"%s%u.%02uV",chargeSoon ? "CHARGE " : "",
                unsigned(voltageMv / 1000),unsigned(voltageMv % 1000 / 10));
        else
            std::snprintf(text,size,"?");
    }
};

struct Sample {
    uint64_t ms;
    uint16_t designMah, remainingMah, rawCc, voltageMv;
    int16_t currentMa, averageMa;
    uint8_t soc;
    bool readable, eligible, counterValid, fullCharge;
    uint16_t fullMah;
    bool lowEndpoint = false; // Valid EDV2 + FD + TDA + BATTPRES observation.
    bool lowBattery = false; // EDV2 alone vetoes inheritance.
    uint16_t cycles = 0;
};

struct TrustRecord {
    uint8_t version, trusted;
    uint16_t designMah, fccMah, cycles;
    uint32_t crc;
};
static_assert(offsetof(TrustRecord, crc) == 8 && sizeof(TrustRecord) == 12);
constexpr uint8_t TrustRecordVersion = 1;

inline TrustRecord makeTrustRecord(bool trusted, const Sample& s = {})
{
    TrustRecord r{TrustRecordVersion, uint8_t(trusted), s.designMah, s.fullMah, s.cycles, 0};
    r.crc = mosaico_gauge::crc32(&r, offsetof(TrustRecord, crc));
    return r;
}

inline bool validTrustRecord(const TrustRecord& r)
{
    return r.version == TrustRecordVersion && r.trusted <= 1 &&
        r.crc == mosaico_gauge::crc32(&r, offsetof(TrustRecord, crc));
}

inline bool inheritBootTrust(bool warmSkip, const TrustRecord& saved, const Sample& s, bool chargeSoon)
{
    const int fccDelta = int(s.fullMah) - saved.fccMah;
    return warmSkip && validTrustRecord(saved) && saved.trusted &&
        s.readable && s.eligible && s.counterValid && !s.lowBattery &&
        s.designMah == saved.designMah && saved.fccMah > 0 && s.fullMah > 0 &&
        s.remainingMah <= s.fullMah && fccDelta >= -5 && fccDelta <= 5 && s.cycles >= saved.cycles &&
        !chargeSoon && !(s.soc >= 50 && s.voltageMv < 3680) &&
        !(s.soc >= 25 && s.voltageMv < 3580);
}

// Presentation only: same-session voltage/coulomb evidence, no power admission.
class Guard {
public:
    static constexpr uint64_t MaxGapMs = 90000; // includes the observed 60 s syslog cadence
    Trust trust() const { return state; }
    bool chargeSoon() const { return warning; }
    Reading reading() const
    {
        if (state == Trust::Trusted && previous.readable && previous.eligible &&
            previous.counterValid && !warning)
            return {Source::Hardware, previous.soc, previous.voltageMv};
        if (state != Trust::Trusted && estimateFcc && !warning)
            return {Source::SoftwareEstimated, estimatedPercent(), previous.voltageMv};
        return {Source::VoltageFallback, std::nullopt, previous.readable ? previous.voltageMv : uint16_t(0)};
    }

    TrustWrite applyBootTrust(bool warmSkip, const TrustRecord& saved, const Sample& s)
    {
        const bool inherit = state != Trust::Untrusted && inheritBootTrust(warmSkip, saved, s, warning);
        invalidate();
        if (!inherit)
            return validTrustRecord(saved) && !saved.trusted ? TrustWrite::None : TrustWrite::Clear;
        state = Trust::Trusted;
        inherited = true;
        design = s.designMah;
        previous = s;
        restart(s);
        setEstimate(s);
        return TrustWrite::None; // The disk witness is already valid; do not refresh it.
    }

    TrustWrite observe(const Sample& sample)
    {
        const auto before = state;
        const bool consecutive = previous.readable && sample.readable &&
            sample.ms > previous.ms && sample.ms - previous.ms <= MaxGapMs;
        const bool gap = previous.readable && sample.ms > previous.ms &&
            sample.ms - previous.ms > MaxGapMs;
        const bool newProfile = sample.eligible && design && sample.designMah != design;
        if (sample.eligible) design = sample.designMah;
        if (gap || newProfile || (sample.readable && !sample.eligible))
            invalidate();

        const int stepCc = counterDelta(previous.rawCc, sample.rawCc);
        const bool ccReset = consecutive && previous.counterValid && sample.counterValid &&
            sample.fullCharge && sample.rawCc == 0 &&
            previous.rawCc != 0 && (stepCc < -1 || stepCc > 0);
        const bool fullAtReset = ccReset && chargedFull(sample) && chargingSince &&
            lastCharging - chargingSince >= FullEvidenceMs && sample.ms - lastCharging <= MaxGapMs;
        if (ccReset)
            invalidate(); // full-charge zeroing, not discharge wrap
        const bool jump = consecutive && usable(previous) && usable(sample) &&
            magnitude(stepCc) > maxCounterStep(previous,sample);
        if (jump) invalidate();
        trackEstimate(sample, consecutive && !newProfile && !ccReset && !jump, stepCc);
        if (fullAtReset) setEstimate(sample);

        const auto discharging = [](const Sample& s) {
            return s.eligible && s.counterValid &&
                s.currentMa < 0 && s.averageMa < 0 && !s.fullCharge;
        };
        if (!consecutive || newProfile || !discharging(previous) || !discharging(sample) ||
            previous.remainingMah == 0 || stepCc < 0) {
            restart(sample);
        } else {
            const int stepRm = int(previous.remainingMah) - sample.remainingMah;
            if (stepRm > stepCc + 2 || stepRm < -1) {
                // An EDV correction is not coulomb tracking and cannot
                // contribute recovery evidence, even if it ends the plateau.
                if (inherited && sample.lowBattery) estimateFcc = 0;
                state = Trust::Untrusted;
                restart(sample);
            } else {
                ++intervals;
                cc += stepCc;
                if (stepCc > 0) ++ccSteps;
                if (stepRm > 0) ++rmSteps;
                const int rm = int(anchorRm) - sample.remainingMah;
                // Earlier recovery needs tighter agreement, real edges, and
                // elapsed evidence. Never shorten the five-count stall check.
                const bool tight = state != Trust::Trusted && cc >= 4 && ccSteps >= 2 &&
                    rmSteps >= 2 && sample.ms - anchorMs >= 60000 && magnitude(rm - cc) <= 1;
                const bool inheritedStall = inherited && cc >= 5 && rm < cc - 2;
                if (((cc >= 5 || tight) && intervals >= 2) || inheritedStall) {
                    // Two native counts cover register quantization and
                    // non-atomic reads. A net plateau fails at +5 counts.
                    if (rm < cc - 2 || rm > cc + 2) {
                        state = Trust::Untrusted;
                        matchingWindows = 0;
                    } else if (ccSteps >= 2 && rmSteps >= 2) {
                        if (++matchingWindows == 2) {
                            state = Trust::Trusted;
                            matchingWindows = 0;
                        }
                        if (state == Trust::Trusted && usable(sample)) setEstimate(sample);
                    } else {
                        matchingWindows = 0;
                    }
                    anchor(sample);
                }
            }
        }

        // Display advisory only. In boot 474 the loaded 96% plateau crossed
        // 3.65 V before the EDV correction. This is not a shutdown threshold.
        const bool loaded = sample.readable && sample.currentMa <= -20 && sample.averageMa <= -20;
        const bool conflict = state != Trust::Trusted || sample.soc > 20;
        if (!consecutive || newProfile || !loaded || !conflict || sample.voltageMv > 3650) {
            lowSamples = 0;
            warning = false;
        }
        if (loaded && conflict && sample.voltageMv <= 3650) {
            if (!lowSamples) lowSince = sample.ms;
            if (lowSamples < 3) ++lowSamples;
            warning = lowSamples >= 3 && sample.ms - lowSince >= 10000;
            if (warning && estimateFcc && estimatedPercent() > 20)
                estimateFcc = 0; // Never revive a conflicting estimate on rebound.
        }
        if (!ccReset && !jump) trackLowEndpoint(sample, consecutive && !newProfile, stepCc);
        previous = sample;
        if (state == before) return TrustWrite::None;
        if (state == Trust::Trusted) return TrustWrite::Save;
        if (state == Trust::Untrusted) {
            inherited = false;
            return TrustWrite::Clear;
        }
        return TrustWrite::None;
    }

    // Epoch changes revoke trust but never clear a recorded decoupling.
    void invalidate()
    {
        if (state == Trust::Trusted) state = Trust::Unknown;
        inherited = false;
        previous = {};
        matchingWindows = lowSamples = 0;
        warning = false;
        estimateFcc = 0;
        low = {};
        chargingSince = lastCharging = steadyFullSince = 0;
    }

private:
    static constexpr uint64_t FullEvidenceMs = 10000;

    static int counterDelta(uint16_t before, uint16_t after)
    {
        const auto delta = static_cast<uint16_t>(after - before);
        return delta < 32768 ? int(delta) : int(delta) - 65536;
    }

    static bool usable(const Sample& s)
    {
        return s.readable && s.eligible && s.counterValid && s.fullMah && s.remainingMah <= s.fullMah;
    }
    static bool chargedFull(const Sample& s)
    {
        // The legacy FC path requires recent sustained positive charge.
        return usable(s) && s.fullCharge && s.soc == 100 && s.remainingMah == s.fullMah &&
            s.voltageMv >= 4150 && s.currentMa >= -3 && s.averageMa >= -3;
    }
    static bool steadyFull(const Sample& s)
    {
        // TP4057 CV tail and post-cutoff rest can both leave gauge FC clear.
        return usable(s) && s.soc == 100 && s.remainingMah == s.fullMah &&
            s.voltageMv >= 4160 && s.currentMa >= -3 && s.averageMa >= -3 &&
            s.currentMa <= 25 && s.averageMa <= 25;
    }
    static int magnitude(int value) { return value < 0 ? -value : value; }
    static int maxCounterStep(const Sample& a, const Sample& b)
    {
        const int load = std::max({magnitude(a.currentMa), magnitude(a.averageMa),
            magnitude(b.currentMa), magnitude(b.averageMa)});
        // Largest endpoint current over the interval, plus two native
        // counts for quantization/skew; reject resets that look like wrap.
        return int((uint64_t(load) * (b.ms - a.ms) + 3599999) / 3600000) + 2;
    }

    void trackEstimate(const Sample& s, bool consecutive, int delta)
    {
        const bool direction = delta > 0 ? s.currentMa < 0 && s.averageMa < 0 :
            delta < 0 ? s.currentMa > 3 && s.averageMa > 3 : true;
        const bool sameSeries = consecutive && usable(s) && usable(previous) && s.fullMah == previous.fullMah;
        if (!sameSeries || !direction) {
            estimateFcc = 0;
            chargingSince = lastCharging = 0;
        } else if (estimateFcc) {
            estimatedRm -= delta;
        }
        if (usable(s) && s.voltageMv >= 4150 && s.currentMa > 3 && s.averageMa > 3) {
            if (!chargingSince) chargingSince = s.ms;
            lastCharging = s.ms;
        } else if (s.currentMa < -3 || s.averageMa < -3 ||
                   s.voltageMv < 4150 || s.ms - lastCharging > MaxGapMs) {
            chargingSince = lastCharging = 0;
        }
        if (chargedFull(s) && chargingSince && lastCharging - chargingSince >= FullEvidenceMs)
            setEstimate(s);
        if (steadyFull(s)) {
            if (!sameSeries || !steadyFull(previous)) steadyFullSince = s.ms;
            if (s.ms - steadyFullSince >= FullEvidenceMs) setEstimate(s);
        }
    }

    void setEstimate(const Sample& s)
    {
        estimateFcc = s.fullMah;
        estimatedRm = s.remainingMah;
    }

    struct LowCharge {
        uint64_t endpointMs = 0, chargeMs = 0, twiceMaMs = 0;
        uint16_t endpointRm = 0;
        int counts = 0, initialCounts = 0;
        unsigned edges = 0;
        bool active = false, charging = false, mixed = false;
    };

    void seedLowEndpoint(const Sample& s, bool charging)
    {
        if (!s.lowEndpoint || s.soc > 2 || s.remainingMah > 1) return;
        // These are display witnesses, not hardware/charge safety limits.
        const bool loadedEmpty = s.soc == 0 && s.remainingMah == 0 && s.voltageMv <= 3550 &&
            s.currentMa <= -20 && s.averageMa <= -20;
        const bool pluggingIn = s.voltageMv >= 3600 && s.voltageMv <= 3750 &&
            s.currentMa >= 10 && s.averageMa >= -30;
        if (!loadedEmpty && !pluggingIn) return;
        low.active = true;
        low.endpointMs = s.ms;
        low.endpointRm = s.remainingMah;
        low.charging = charging;
        low.chargeMs = s.ms;
        low.mixed = pluggingIn && !charging;
    }

    void trackLowEndpoint(const Sample& s, bool consecutive, int delta)
    {
        if (!usable(s) || s.designMah != 65 || s.fullMah != 65 || s.fullCharge ||
            state == Trust::Trusted || estimateFcc) {
            low = {};
            return;
        }
        if (!consecutive || !usable(previous) || previous.fullMah != s.fullMah) low = {};
        const bool charging = s.currentMa >= 10 && s.averageMa >= 10;
        if (!low.active) {
            seedLowEndpoint(s, charging);
            return;
        }
        if (!charging) {
            // A single zero-progress sample across plug-in may have lagging
            // average current. It is not an interval of proven charge.
            if (!low.charging && !low.mixed && s.ms - low.endpointMs <= 65000 &&
                s.currentMa >= 10 && s.averageMa >= -30 && delta == 0 &&
                s.remainingMah == previous.remainingMah) {
                low.mixed = true;
                return;
            }
            low = {};
            seedLowEndpoint(s, false);
            return;
        }
        if ((!low.charging && s.ms - low.endpointMs > 150000) ||
            delta > 0 || s.remainingMah < previous.remainingMah) {
            low = {};
            return;
        }
        low.counts -= delta;
        if (delta < 0) ++low.edges;
        if (magnitude(int(s.remainingMah) - low.endpointRm - low.counts) > 1) {
            low = {};
            return;
        }
        if (!low.charging) {
            low.charging = true;
            low.chargeMs = s.ms;
            low.initialCounts = low.counts;
        } else {
            low.twiceMaMs += uint64_t(s.currentMa + previous.currentMa) * (s.ms - previous.ms);
        }
        if (low.counts < 4 || low.edges < 3 || s.ms - low.chargeMs < 120000 ||
            s.voltageMv < 3750 || warning) return;
        // Independent endpoint-current plausibility, not calibrated metrology.
        const int integrated = int((low.twiceMaMs + 3600000) / 7200000);
        if (magnitude(low.counts - low.initialCounts - integrated) <= 2) {
            estimateFcc = s.fullMah;
            estimatedRm = low.endpointRm + low.counts;
        }
        low = {};
    }
    uint8_t estimatedPercent() const
    {
        const int clamped = estimatedRm < 0 ? 0 : estimatedRm > estimateFcc ? estimateFcc : estimatedRm;
        return static_cast<uint8_t>((clamped * 100 + estimateFcc / 2) / estimateFcc);
    }

    void anchor(const Sample& sample)
    {
        anchorRm = sample.remainingMah;
        anchorMs = sample.ms;
        cc = intervals = ccSteps = rmSteps = 0;
    }
    void restart(const Sample& sample)
    {
        anchor(sample);
        matchingWindows = 0;
    }

    Sample previous{};
    Trust state = Trust::Unknown;
    uint16_t design = 0, anchorRm = 0;
    int cc = 0;
    unsigned intervals = 0, ccSteps = 0, rmSteps = 0, matchingWindows = 0;
    uint64_t lowSince = 0, anchorMs = 0;
    uint64_t chargingSince = 0, lastCharging = 0, steadyFullSince = 0;
    int32_t estimatedRm = 0;
    uint16_t estimateFcc = 0;
    unsigned lowSamples = 0;
    LowCharge low;
    bool warning = false, inherited = false;
};

// Debounced evidence of external power; USB enumeration is not a VBUS
// measurement. Without it we require positive net charge on both readings.
class ColdReloadGate {
public:
    void observe(uint64_t now, bool valid, int current, int average, bool usbActive, uint32_t detaches)
    {
        if (now < last) return; // a cached sweep older than a live check
        const bool powered = valid && current >= -3 && average >= -3 &&
            (usbActive || (current > 3 && average > 3));
        if (!seen || !powered || now - last > Guard::MaxGapMs || detaches != lastDetach)
            first = now;
        seen = powered;
        last = now;
        lastDetach = detaches;
    }
    bool ready(uint64_t now) const
    {
        return seen && last - first >= 10000 && now >= last && now - last <= Guard::MaxGapMs;
    }
    bool checkProfile(uint64_t now, bool knownCold) const
    {
        return (!waiting && !knownCold) || ready(now);
    }
    void defer() { waiting = true; }
    void verified() { waiting = false; }
    bool needsPower() const { return waiting; }
    bool authorizeBoot(uint64_t now, bool enterCfg)
    {
        if (attempted || !ready(now)) return false;
        if (enterCfg) attempted = true; // before submission; unknown ACK is terminal
        return true;
    }

private:
    uint64_t first = 0, last = 0;
    uint32_t lastDetach = 0;
    bool seen = false, waiting = false, attempted = false;
};
} // namespace mosaico_gauge_trust
