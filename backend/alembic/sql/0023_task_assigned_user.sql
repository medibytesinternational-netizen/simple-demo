-- AZ-10: a task given to a registered staff member records their user id; the name and role are taken from the staff
-- directory. Empty for a name outside the directory (a pharmacist, say), which stays allowed. Who may work a task is
-- unchanged (still by role).
ALTER TABLE tasks ADD COLUMN assigned_user_id varchar(64);
ALTER TABLE tasks ADD CONSTRAINT tasks_assigned_user_fk FOREIGN KEY (tenant_id, assigned_user_id)
  REFERENCES users (tenant_id, id) DEFERRABLE INITIALLY DEFERRED;
