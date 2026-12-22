//===-- ValueObjectAddressSpaceTest.cpp -----------------------------------===//
//
// Part of the LLVM Project, under the Apache License v2.0 with LLVM Exceptions.
// See https://llvm.org/LICENSE.txt for license information.
// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
//
//===----------------------------------------------------------------------===//

#include "Plugins/Platform/Linux/PlatformLinux.h"
#include "Plugins/ScriptInterpreter/None/ScriptInterpreterNone.h"
#include "Plugins/TypeSystem/Clang/TypeSystemClang.h"
#include "TestingSupport/SubsystemRAII.h"
#include "TestingSupport/Symbol/ClangTestUtils.h"
#include "lldb/Core/Debugger.h"
#include "lldb/Core/Value.h"
#include "lldb/Host/FileSystem.h"
#include "lldb/Host/HostInfo.h"
#include "lldb/Target/ExecutionContext.h"
#include "lldb/Target/Platform.h"
#include "lldb/Target/Process.h"
#include "lldb/Target/Target.h"
#include "lldb/Target/Thread.h"
#include "lldb/Utility/ArchSpec.h"
#include "lldb/Utility/DataExtractor.h"
#include "lldb/Utility/Endian.h"
#include "lldb/Utility/Listener.h"
#include "lldb/ValueObject/ValueObjectConstResult.h"
#include "gmock/gmock.h"
#include "gtest/gtest.h"
#include <cstring>
#include <vector>

using namespace lldb;
using namespace lldb_private;
using namespace lldb_private::clang_utils;

namespace {
/// The address space that has the pointers of the thread of the test.
const lldb::addr_space_t g_pointer_space = 3;

/// A process that keeps the addresses of its memory accesses. What it reads
/// in an address space is the id of the address space in every byte.
struct RecordingProcess : Process {
  RecordingProcess(TargetSP target_sp, ListenerSP listener_sp)
      : Process(target_sp, listener_sp) {}
  llvm::StringRef GetPluginName() override { return "recording"; }
  bool CanDebug(TargetSP, bool) override { return true; }
  bool IsAlive() override { return true; }
  Status DoDestroy() override { return {}; }
  void RefreshStateAfterStop() override {}
  bool DoUpdateThreadList(ThreadList &, ThreadList &) override { return false; }

  /// Gives the pointers of the thread \a tid the address space
  /// g_pointer_space.
  void SetAddressSpacesOfThread(lldb::tid_t tid) {
    SetAddressSpaces(
        {{"pointers", g_pointer_space, false, std::nullopt, {tid}}});
  }

  size_t DoReadMemory(const ProcessAddress &process_addr, void *buf,
                      size_t size, Status &error) override {
    m_reads.push_back(process_addr);
    std::memset(buf, static_cast<int>(process_addr.GetAddressSpace()), size);
    return size;
  }

  size_t DoWriteMemory(const ProcessAddress &process_addr, const void *buf,
                       size_t size, Status &error) override {
    m_writes.push_back(process_addr);
    return size;
  }

  std::vector<ProcessAddress> m_reads;
  std::vector<ProcessAddress> m_writes;
};

struct DummyThread : Thread {
  using Thread::Thread;
  ~DummyThread() override { DestroyThread(); }
  void RefreshStateAfterStop() override {}
  RegisterContextSP GetRegisterContext() override { return nullptr; }
  RegisterContextSP CreateRegisterContextForFrame(StackFrame *) override {
    return nullptr;
  }
  bool CalculateStopInfo() override { return false; }
};

class ValueObjectAddressSpaceTest : public ::testing::Test {
  SubsystemRAII<FileSystem, HostInfo, platform_linux::PlatformLinux,
                ScriptInterpreterNone>
      m_subsystems;

protected:
  void SetUp() override {
    ArchSpec arch("x86_64-pc-linux");
    Platform::SetHostPlatform(
        platform_linux::PlatformLinux::CreateInstance(true, &arch));
    m_debugger_sp = Debugger::CreateInstance();
    ASSERT_TRUE(m_debugger_sp);
    PlatformSP platform_sp;
    m_debugger_sp->GetTargetList().CreateTarget(
        *m_debugger_sp, "", arch, eLoadDependentsNo, platform_sp, m_target_sp);
    ASSERT_TRUE(m_target_sp);
    m_process_sp = std::make_shared<RecordingProcess>(
        m_target_sp, Listener::MakeListener("dummy"));
    struct TargetHack : Target {
      void SetProcess(ProcessSP process) { m_process_sp = std::move(process); }
    };
    static_cast<TargetHack *>(m_target_sp.get())->SetProcess(m_process_sp);
    m_thread_sp = std::make_shared<DummyThread>(*m_process_sp, /*tid=*/7);
    m_process_sp->GetThreadList().AddThread(m_thread_sp);
    m_process_sp->SetAddressSpacesOfThread(7);

    m_holder = std::make_unique<TypeSystemClangHolder>("test");
    m_int_type = m_holder->GetAST()->GetBasicType(eBasicTypeInt);
    ASSERT_TRUE(m_int_type.IsValid());
  }

  /// Makes an `int *` with the value \a pointer for \a exe_scope.
  ValueObjectSP MakePointer(ExecutionContextScope *exe_scope, addr_t pointer) {
    DataExtractor data(&pointer, sizeof(pointer), endian::InlHostByteOrder(),
                       sizeof(void *));
    return ValueObjectConstResult::Create(exe_scope,
                                          m_int_type.GetPointerType(), "p",
                                          data);
  }

  DebuggerSP m_debugger_sp;
  TargetSP m_target_sp;
  std::shared_ptr<RecordingProcess> m_process_sp;
  ThreadSP m_thread_sp;
  std::unique_ptr<TypeSystemClangHolder> m_holder;
  CompilerType m_int_type;
};
} // namespace

// A load address without an address space is a pointer of the thread that
// reads it.
TEST_F(ValueObjectAddressSpaceTest, ValueIsPointerOfThread) {
  Value value(Scalar(0x8000));
  value.SetValueType(Value::ValueType::LoadAddress);
  value.SetCompilerType(m_int_type);

  ExecutionContext thread_ctx(m_thread_sp);
  const ProcessSP process_sp = m_process_sp;
  ExecutionContext process_ctx(process_sp);
  EXPECT_EQ(value.GetLoadProcessAddress(&thread_ctx),
            ProcessAddress(0x8000, g_pointer_space));
  EXPECT_EQ(value.GetLoadProcessAddress(&process_ctx), ProcessAddress(0x8000));
  EXPECT_EQ(value.GetLoadProcessAddress(nullptr), ProcessAddress(0x8000));

  DataExtractor data;
  ASSERT_TRUE(value.GetValueAsData(&thread_ctx, data, nullptr).Success());
  EXPECT_THAT(m_process_sp->m_reads,
              testing::ElementsAre(ProcessAddress(0x8000, g_pointer_space)));
  lldb::offset_t offset = 0;
  EXPECT_EQ(data.GetU8(&offset), g_pointer_space);

  // One that has an address space is an address of it for every thread, and
  // a copy of the value keeps it.
  value.SetAddressSpace(LLDB_DEFAULT_ADDRESS_SPACE_ID);
  const Value copy(value);
  EXPECT_EQ(copy.GetLoadProcessAddress(&thread_ctx), ProcessAddress(0x8000));
  ASSERT_TRUE(value.GetValueAsData(&thread_ctx, data, nullptr).Success());
  offset = 0;
  EXPECT_EQ(data.GetU8(&offset), LLDB_DEFAULT_ADDRESS_SPACE_ID);
}

// What a pointer of a thread points to is in the address space that has the
// pointers of the thread.
TEST_F(ValueObjectAddressSpaceTest, PointeeOfThread) {
  ValueObjectSP pointer_sp = MakePointer(m_thread_sp.get(), 0x8000);
  ASSERT_TRUE(pointer_sp);

  AddressType address_type = eAddressTypeInvalid;
  EXPECT_EQ(pointer_sp->GetPointerProcessAddress(&address_type),
            ProcessAddress(0x8000, g_pointer_space));
  EXPECT_EQ(address_type, eAddressTypeLoad);
  // A plain address is one of the default address space, which does not have
  // the pointee.
  EXPECT_EQ(pointer_sp->GetPointerValue().address, LLDB_INVALID_ADDRESS);

  // The pointee is read, and written, in the address space of the thread.
  Status error;
  ValueObjectSP pointee_sp = pointer_sp->Dereference(error);
  ASSERT_TRUE(error.Success()) << error.AsCString();
  ASSERT_TRUE(pointee_sp);
  EXPECT_EQ(pointee_sp->GetValueAsUnsigned(0), 0x03030303u);
  EXPECT_FALSE(m_process_sp->m_reads.empty());
  EXPECT_THAT(m_process_sp->m_reads,
              testing::Each(ProcessAddress(0x8000, g_pointer_space)));
  EXPECT_EQ(pointee_sp->GetProcessAddressOf(),
            ProcessAddress(0x8000, g_pointer_space));
  EXPECT_EQ(pointee_sp->GetAddressOf().address, LLDB_INVALID_ADDRESS);

  EXPECT_TRUE(pointee_sp->SetValueFromCString("5", error))
      << error.AsCString();
  EXPECT_THAT(m_process_sp->m_writes,
              testing::ElementsAre(ProcessAddress(0x8000, g_pointer_space)));

  // So are the items that it points to.
  m_process_sp->m_reads.clear();
  DataExtractor data;
  EXPECT_EQ(pointer_sp->GetPointeeData(data, /*item_idx=*/1, /*item_count=*/2),
            8u);
  EXPECT_THAT(m_process_sp->m_reads,
              testing::ElementsAre(ProcessAddress(0x8004, g_pointer_space)));
}

// Without a thread, a pointer points to the default address space.
TEST_F(ValueObjectAddressSpaceTest, PointeeWithoutThread) {
  ValueObjectSP pointer_sp = MakePointer(m_process_sp.get(), 0x8000);
  ASSERT_TRUE(pointer_sp);
  EXPECT_EQ(pointer_sp->GetPointerProcessAddress(), ProcessAddress(0x8000));
  EXPECT_EQ(pointer_sp->GetPointerValue().address, 0x8000u);

  Status error;
  ValueObjectSP pointee_sp = pointer_sp->Dereference(error);
  ASSERT_TRUE(error.Success()) << error.AsCString();
  ASSERT_TRUE(pointee_sp);
  EXPECT_EQ(pointee_sp->GetValueAsUnsigned(1), 0u);
  EXPECT_EQ(pointee_sp->GetAddressOf().address, 0x8000u);
}
