//! Child processes that cannot outlive ClaudeDive.

use anyhow::Result;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::os::windows::process::CommandExt;
use std::process::{Child, Command};
use windows::Win32::Foundation::HANDLE;
use windows::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation, SetInformationJobObject,
};
use windows::Win32::System::Threading::{CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW};

/// Windows ends every process in the job when the last handle closes, which
/// also happens if ClaudeDive crashes. Nothing keeps running unseen.
pub struct Job(OwnedHandle);

impl Job {
    pub fn containing(child: &Child) -> Result<Job> {
        unsafe {
            let handle = CreateJobObjectW(None, None)?;
            let job = Job(OwnedHandle::from_raw_handle(handle.0));
            job.limit(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)?;
            AssignProcessToJobObject(handle, HANDLE(child.as_raw_handle()))?;
            Ok(job)
        }
    }

    fn limit(&self, flags: JOB_OBJECT_LIMIT) -> Result<()> {
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = flags;
        unsafe {
            SetInformationJobObject(
                HANDLE(self.0.as_raw_handle()),
                JobObjectExtendedLimitInformation,
                (&raw const info).cast(),
                size_of_val(&info) as u32,
            )?;
        }
        Ok(())
    }

    /// Lets the remaining processes live on, for example an app that a
    /// finished command has started for the user.
    pub fn release(self) -> Result<()> {
        self.limit(JOB_OBJECT_LIMIT(0))
    }
}

pub fn hide_console(command: &mut Command) {
    command.creation_flags(CREATE_NO_WINDOW.0 | CREATE_NEW_PROCESS_GROUP.0);
}
