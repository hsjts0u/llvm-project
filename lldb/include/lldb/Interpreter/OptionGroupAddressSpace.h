//===----------------------------------------------------------------------===//
//
// Part of the LLVM Project, under the Apache License v2.0 with LLVM Exceptions.
// See https://llvm.org/LICENSE.txt for license information.
// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
//
//===----------------------------------------------------------------------===//

#ifndef LLDB_INTERPRETER_OPTIONGROUPADDRESSSPACE_H
#define LLDB_INTERPRETER_OPTIONGROUPADDRESSSPACE_H

#include "lldb/Interpreter/OptionValueString.h"
#include "lldb/Interpreter/Options.h"
#include "lldb/Utility/ProcessAddress.h"
#include "llvm/Support/Error.h"

namespace lldb_private {

/// The "--address-space <name>" option of a command that takes an address.
class OptionGroupAddressSpace : public OptionGroup {
public:
  OptionGroupAddressSpace();

  ~OptionGroupAddressSpace() override = default;

  llvm::ArrayRef<OptionDefinition> GetDefinitions() override;

  Status SetOptionValue(uint32_t option_idx, llvm::StringRef option_value,
                        ExecutionContext *execution_context) override;

  void OptionParsingStarting(ExecutionContext *execution_context) override;

  bool AnyOptionWasSet() const { return m_address_space.OptionWasSet(); }

  /// Get \a addr in the address space that the option names. If the option
  /// was not set, \a addr is a pointer of the thread of \a exe_ctx, which is
  /// an address of the address space that lists the thread, and of the
  /// default address space without one.
  ///
  /// An address in a thread specific address space is for the thread of
  /// \a exe_ctx.
  ///
  /// \return
  ///     The address, or an error if the process of \a exe_ctx does not have
  ///     the address space, or if the address space is thread specific and
  ///     \a exe_ctx has no thread.
  llvm::Expected<ProcessAddress>
  GetProcessAddress(const ExecutionContext &exe_ctx, lldb::addr_t addr) const;

protected:
  OptionValueString m_address_space;
};

} // namespace lldb_private

#endif // LLDB_INTERPRETER_OPTIONGROUPADDRESSSPACE_H
