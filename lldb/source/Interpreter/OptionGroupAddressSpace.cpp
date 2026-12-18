//===----------------------------------------------------------------------===//
//
// Part of the LLVM Project, under the Apache License v2.0 with LLVM Exceptions.
// See https://llvm.org/LICENSE.txt for license information.
// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
//
//===----------------------------------------------------------------------===//

#include "lldb/Interpreter/OptionGroupAddressSpace.h"

#include "lldb/Host/OptionParser.h"
#include "lldb/Target/ExecutionContext.h"
#include "lldb/Target/Process.h"
#include "lldb/Target/Thread.h"
#include "lldb/Utility/AddressSpace.h"

using namespace lldb;
using namespace lldb_private;

static const uint32_t SHORT_OPTION_ADDRESS_SPACE = 0x61737063; // 'aspc'

static constexpr OptionDefinition g_option_table[] = {
    {LLDB_OPT_SET_1, false, "address-space", SHORT_OPTION_ADDRESS_SPACE,
     OptionParser::eRequiredArgument, nullptr, {}, 0, eArgTypeName,
     "The name of the address space of the address. An address in a thread "
     "specific address space is for the selected thread. Defaults to the "
     "default address space."},
};

OptionGroupAddressSpace::OptionGroupAddressSpace() = default;

llvm::ArrayRef<OptionDefinition> OptionGroupAddressSpace::GetDefinitions() {
  return llvm::ArrayRef(g_option_table);
}

Status
OptionGroupAddressSpace::SetOptionValue(uint32_t option_idx,
                                        llvm::StringRef option_arg,
                                        ExecutionContext *execution_context) {
  assert(option_idx == 0 && "Only one option in the address space group!");
  return m_address_space.SetValueFromString(option_arg);
}

void OptionGroupAddressSpace::OptionParsingStarting(
    ExecutionContext *execution_context) {
  m_address_space.Clear();
}

llvm::Expected<ProcessAddress>
OptionGroupAddressSpace::GetProcessAddress(const ExecutionContext &exe_ctx,
                                           lldb::addr_t addr) const {
  if (!m_address_space.OptionWasSet())
    return ProcessAddress(addr);

  Process *process = exe_ctx.GetProcessPtr();
  if (!process)
    return llvm::createStringError("an address space requires a process");
  llvm::Expected<AddressSpaceInfo> info =
      process->GetAddressSpaceInfo(m_address_space.GetCurrentValueAsRef());
  if (!info)
    return info.takeError();
  if (!info->is_thread_specific)
    return ProcessAddress(addr, info->space_id);

  Thread *thread = exe_ctx.GetThreadPtr();
  if (!thread)
    return llvm::createStringError(
        "address space \"%s\" is thread specific and no thread is selected",
        info->name.c_str());
  return ProcessAddress(addr, info->space_id, thread->GetID());
}
