#pragma once
#include "mosaico_factory_scale_storage_model.h"

namespace mosaico_factory_scale_journal {
inline constexpr const char* nvsNamespace="gscale_f3_v1";
inline constexpr const char* nvsSlotKeys[2]={"recover0","recover1"};
#ifdef ESP_PLATFORM
Status loadNvs(const std::array<uint8_t,6>& expectedMac,StorageWorkspace& work);
// Caller keeps transaction, OTA lease and stable-voltage protection for the
// ENTIRE call. No locks, voltage checks, or hardware writes are implemented here.
// next must not alias work.scratch or either loaded record. On success loaded
// is freshly reloaded; only Ready plus selected>=0 is a usable current record.
Status saveNvs(const Record& next,const WriteAdmission& admission,StorageWorkspace& work);
#endif
} // namespace mosaico_factory_scale_journal
