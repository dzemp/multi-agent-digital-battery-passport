-- Optional access paths for schema version 4. No table, row, history, or permission changes.
SET XACT_ABORT ON;
SET NOCOUNT ON;
SET LOCK_TIMEOUT 15000;

IF OBJECT_ID(N'dbp.SchemaInfo', N'U') IS NULL
    THROW 50002, 'Read indexes require an existing passport schema version 4. No changes were made.', 1;
DECLARE @version int;
EXEC sys.sp_executesql N'SELECT @version = schema_version FROM dbp.SchemaInfo WHERE component = ''dbp''',
    N'@version int OUTPUT', @version OUTPUT;
IF @version IS NULL OR @version <> 4
    THROW 50002, 'Read indexes require passport schema version 4. No changes were made.', 1;

BEGIN TRY
    BEGIN TRANSACTION;
    DECLARE @lock int;
    EXEC @lock = sys.sp_getapplock @Resource = N'dbp-read-indexes', @LockMode = 'Exclusive',
        @LockOwner = 'Transaction', @LockTimeout = 15000;
    IF @lock < 0
        THROW 50002, 'Could not acquire the passport read-index installation lock.', 1;

    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.AgentFacts') AND name = N'IX_AgentFacts_KindSubject')
        CREATE NONCLUSTERED INDEX IX_AgentFacts_KindSubject ON dbp.AgentFacts (kind, subject);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.AgentTasks') AND name = N'IX_AgentTasks_Subject')
        CREATE NONCLUSTERED INDEX IX_AgentTasks_Subject ON dbp.AgentTasks (subject) INCLUDE (created_utc, role, actor);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.Evidence') AND name = N'IX_Evidence_Lot')
        CREATE NONCLUSTERED INDEX IX_Evidence_Lot ON dbp.Evidence (lot_id);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.Reviews') AND name = N'IX_Reviews_Lot')
        CREATE NONCLUSTERED INDEX IX_Reviews_Lot ON dbp.Reviews (lot_id);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.ComplianceCases') AND name = N'IX_ComplianceCases_LotStatus')
        CREATE NONCLUSTERED INDEX IX_ComplianceCases_LotStatus ON dbp.ComplianceCases (lot_id, status);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.SecondLifeRequests') AND name = N'IX_SecondLifeRequests_Battery')
        CREATE NONCLUSTERED INDEX IX_SecondLifeRequests_Battery ON dbp.SecondLifeRequests (battery_id);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.LifecycleEvents') AND name = N'IX_LifecycleEvents_Battery')
        CREATE NONCLUSTERED INDEX IX_LifecycleEvents_Battery ON dbp.LifecycleEvents (battery_id);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.ConnectorMessages') AND name = N'IX_ConnectorMessages_SubjectType')
        CREATE NONCLUSTERED INDEX IX_ConnectorMessages_SubjectType ON dbp.ConnectorMessages (subject, message_type);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.PackageLots') AND name = N'IX_PackageLots_Lot')
        CREATE NONCLUSTERED INDEX IX_PackageLots_Lot ON dbp.PackageLots (lot_id);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.PackageComposition') AND name = N'IX_PackageComposition_Lot')
        CREATE NONCLUSTERED INDEX IX_PackageComposition_Lot ON dbp.PackageComposition (lot_id);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.PassportLinks') AND name = N'IX_PassportLinks_Type')
        CREATE NONCLUSTERED INDEX IX_PassportLinks_Type ON dbp.PassportLinks (link_type, linked_id);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.AuditEvents') AND name = N'IX_AuditEvents_SubjectEvent')
        CREATE NONCLUSTERED INDEX IX_AuditEvents_SubjectEvent ON dbp.AuditEvents (subject, event_id DESC);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.Outbox') AND name = N'IX_Outbox_StatusId')
        CREATE NONCLUSTERED INDEX IX_Outbox_StatusId ON dbp.Outbox (status, outbox_id) INCLUDE (lease_until, created_utc);
    IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbp.Outbox') AND name = N'IX_Outbox_KindSubject')
        CREATE NONCLUSTERED INDEX IX_Outbox_KindSubject ON dbp.Outbox (kind, subject);
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
